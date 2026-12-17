"""--json on every CLI verb (#617).

Every leaf verb takes ``--json``. A verb whose handler emits its own JSON (native) is left alone; a verb whose
handler prints text only (envelope) gets one JSON document from ``main()`` in its place:
``{"command", "ok", "exit_code", "output": [lines]}``. Three verbs are exempt: ``hook run`` (the hook protocol's own
JSON), ``mcp`` and ``serve`` (long-running servers). The lists below are this test's own: a verb added to the CLI
fails ``test_every_leaf_is_placed`` until it is put in one of them.
"""

import argparse
import json
import sys
from unittest.mock import patch

import pytest

EXEMPT = {"hook run", "mcp", "serve"}
ENVELOPE = {
    "instructions init", "instructions search", "instructions mine", "instructions help", "instructions status",
    "instructions audit", "daemon start", "daemon stop", "daemon status", "daemon jobs", "daemon wait",
    "rooms list", "rooms add", "rooms rename", "rooms remove", "rooms propose", "rooms apply",
    "update configure", "update check", "update plan", "palace set-embedder", "pending drain",
    "tunnels propose", "tunnels prune", "wings split", "kg normalize",
    "init", "mine", "sweep", "sync", "split", "export", "wake-up", "compress", "rules", "lookup-indexes", "repair",
    "repair-status", "migrate", "migrate-to-postgres", "migrate-wings", "purge", "replay",
}  # fmt: skip
NATIVE = {
    "search", "list", "move", "bulk-move", "graph", "cypher", "prune", "rename-wing", "window", "source",
    "hallways", "audit", "status", "doctor", "stats", "tags", "overlap", "why", "mined", "reconcile-docs",
    "checkpoint", "taxonomy", "walk", "rate", "tunnels", "wings",
    "logstream append", "logstream list", "logstream wait", "logstream watch", "logstream ack", "logstream sync",
    "task create", "task launch", "artifact put", "artifact get",
    "drawer get", "drawer add", "drawer delete", "drawer update", "duplicate check",
    "hallway list", "hallway delete", "aaak spec", "diary write", "diary read", "diary agents",
    "kg add", "kg invalidate", "kg timeline",
}  # fmt: skip

# the handler main() dispatches each verb's family to
_FAMILY = {
    "instructions": "cmd_instructions",
    "daemon": "cmd_daemon",
    "rooms": "cmd_rooms",
    "update": "cmd_update",
    "palace": "cmd_palace_set_embedder",
    "pending": "cmd_pending",
    "tunnels": "cmd_tunnels",
    "wings": "cmd_wings",
    "kg": "cmd_kg",
    "wake-up": "cmd_wakeup",
}


class _Stop(BaseException):
    pass


def _real_parser():
    """The CLI's own parser, built by main() and taken before anything dispatches."""
    import mempalace.cli as cli

    got = {}

    def grab(self, *a, **k):
        got["p"] = self
        raise _Stop

    with (
        patch.object(sys, "argv", ["mempalace"]),
        patch.object(argparse.ArgumentParser, "parse_args", grab),
    ):
        with pytest.raises(_Stop):
            cli.main()
    return got["p"]


def _leaves(parser):
    out = {}

    def walk(node, words):
        subs = [a for a in node._actions if isinstance(a, argparse._SubParsersAction)]
        if not subs:
            out[" ".join(words)] = node
            return
        if words and "--json" in {o for a in node._actions for o in a.option_strings}:
            out[" ".join(words)] = node
        for s in subs:
            for name, child in s.choices.items():
                walk(child, words + [name])

    walk(parser, [])
    return out


def _dummy_args(leaf):
    """Values for a leaf's required positionals and options, enough for it to parse."""

    def value(a):
        return str(a.choices[0] if a.choices else ("1" if a.type in (int, float) else "x"))

    argv = []
    for a in leaf._actions:
        if isinstance(a, argparse._SubParsersAction) or a.nargs == 0:
            continue
        if a.option_strings and not a.required:
            continue
        if a.nargs in ("?", "*"):
            continue
        argv += ([a.option_strings[0]] if a.option_strings else []) + [value(a)]
    for g in leaf._mutually_exclusive_groups:  # a required group: its first member
        if g.required:
            a = g._group_actions[0]
            argv += ([a.option_strings[0]] if a.option_strings else []) + (
                [] if a.nargs == 0 else [value(a)]
            )
    return argv


PARSER = _real_parser()
LEAVES = _leaves(PARSER)


def _argv(verb, *extra):
    return [*verb.split(), *_dummy_args(LEAVES[verb]), *extra]


def test_every_leaf_is_placed():
    assert not (EXEMPT & ENVELOPE or EXEMPT & NATIVE or ENVELOPE & NATIVE)
    assert set(LEAVES) == EXEMPT | ENVELOPE | NATIVE


def test_the_code_places_them_the_same_way():
    import mempalace.cli as cli

    assert set(cli._JSON_EXEMPT) == EXEMPT
    assert set(cli._JSON_ENVELOPE) == ENVELOPE


@pytest.mark.parametrize("verb", sorted(set(LEAVES) - {"hook run"}))
def test_every_leaf_takes_json(verb):
    args = PARSER.parse_args(_argv(verb, "--json"))
    assert args.json is True


def _run(argv, monkeypatch, capsys, handler, stub):
    import mempalace.cli as cli

    monkeypatch.setattr(cli, handler, stub)
    monkeypatch.setattr(sys, "argv", ["mempalace", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as e:
        code = e.code
    return code, capsys.readouterr()


def _handler(verb):
    first = verb.split()[0]
    return _FAMILY.get(first) or _FAMILY.get(verb) or "cmd_" + verb.replace("-", "_")


def _prints_text(args):
    print("line one")
    print("line two")


@pytest.mark.parametrize("verb", sorted(ENVELOPE))
def test_text_only_verb_answers_json_with_one_document(verb, monkeypatch, capsys):
    code, out = _run(_argv(verb, "--json"), monkeypatch, capsys, _handler(verb), _prints_text)
    assert code in (0, None)
    assert json.loads(out.out) == {
        "command": verb,
        "ok": True,
        "exit_code": 0,
        "output": ["line one", "line two"],
    }


def test_envelope_works_with_the_flag_before_the_verb(monkeypatch, capsys):
    code, out = _run(["--json", "wake-up"], monkeypatch, capsys, "cmd_wakeup", _prints_text)
    assert json.loads(out.out)["output"] == ["line one", "line two"]


def test_envelope_carries_the_exit_code(monkeypatch, capsys):
    def fails(args):
        print("partial")
        sys.exit(3)

    code, out = _run(["repair-status", "--json"], monkeypatch, capsys, "cmd_repair_status", fails)
    assert code == 3
    assert json.loads(out.out) == {
        "command": "repair-status",
        "ok": False,
        "exit_code": 3,
        "output": ["partial"],
    }


def test_envelope_reports_an_exception_and_exits_1(monkeypatch, capsys):
    def breaks(args):
        print("before")
        raise RuntimeError("boom")

    code, out = _run(["wake-up", "--json"], monkeypatch, capsys, "cmd_wakeup", breaks)
    assert code == 1
    doc = json.loads(out.out)
    assert doc["ok"] is False and doc["exit_code"] == 1 and doc["output"] == ["before"]
    assert doc["error"] == "RuntimeError: boom"


def test_a_native_verb_is_not_wrapped(monkeypatch, capsys):
    def native(args):
        print(json.dumps({"total_drawers": 1}))

    code, out = _run(["status", "--json"], monkeypatch, capsys, "cmd_status", native)
    assert json.loads(out.out) == {"total_drawers": 1}


def test_without_json_the_text_is_unchanged(monkeypatch, capsys):
    code, out = _run(["wake-up"], monkeypatch, capsys, "cmd_wakeup", _prints_text)
    assert out.out == "line one\nline two\n"


@pytest.mark.parametrize("verb,handler", [("mcp", "cmd_mcp"), ("serve", "cmd_serve")])
def test_an_exempt_verb_is_not_wrapped(verb, handler, monkeypatch, capsys):
    code, out = _run([verb, "--json"], monkeypatch, capsys, handler, _prints_text)
    assert out.out == "line one\nline two\n"
