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
    "palace set-embedder", "pending drain",
    "tunnels propose", "tunnels prune", "wings split", "kg normalize",
    "init", "mine", "sweep", "sync", "split", "export", "wake-up", "compress", "rules", "lookup-indexes", "repair",
    "repair-status", "migrate", "migrate-to-postgres", "migrate-wings", "purge", "replay",
}  # fmt: skip
NATIVE = {
    "search", "list", "move", "bulk-move", "graph", "cypher", "prune", "rename-wing", "window", "source",
    "hallways", "audit", "status", "doctor", "stats", "tags", "overlap", "why", "mined", "mined-status", "reconcile-docs",
    "checkpoint", "taxonomy", "walk", "rate", "tunnels", "wings",
    "logstream append", "logstream list", "logstream wait", "logstream watch", "logstream ack", "logstream sync",
    "task create", "task launch", "artifact put", "artifact get",
    "drawer get", "drawer add", "drawer delete", "drawer update", "duplicate check",
    "hallway list", "hallway delete", "aaak spec", "diary write", "diary read", "diary agents",
    "kg add", "kg invalidate", "kg timeline", "kg dedup",
    "update configure", "update check", "update plan",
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


def _run(argv, monkeypatch, capsys, handler=None, stub=None):
    import mempalace.cli as cli

    if handler:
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


# ── prompts under --json ─────────────────────────────────────────────
# Six enveloped verbs can ask on stdin, each through input(): init (entities, rooms, external LLM consent, "Mine this
# directory now? [Y/n]"), sync, purge, repair, migrate (confirm_destructive_action) and migrate-wings. Under the
# envelope stdout is captured, so a prompt would be invisible and wait forever; it fails fast instead.
PROMPTING = {"init", "sync", "purge", "repair", "migrate", "migrate-wings"}


@pytest.mark.parametrize("verb", sorted(PROMPTING))
def test_a_prompt_under_json_fails_fast_without_reading_stdin(verb, monkeypatch, capsys):
    import io

    ran_past_the_question = []

    def asks(args):
        print("about to ask")
        answer = input("  Continue? [y/N]: ")
        ran_past_the_question.append(answer)

    stdin = io.StringIO("y\n")
    stdin.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", stdin)
    code, out = _run(_argv(verb, "--json"), monkeypatch, capsys, _handler(verb), asks)
    assert code == 64
    doc = json.loads(out.out)
    assert doc["ok"] is False and doc["exit_code"] == 64 and doc["output"] == ["about to ask"]
    assert "'Continue? [y/N]:'" in doc["error"] and "--yes" in doc["error"]
    assert ran_past_the_question == []
    assert stdin.read() == "y\n", "the answer on stdin was consumed"


def test_a_prompt_that_catches_eoferror_or_exception_still_stops(monkeypatch, capsys):
    """init's mine question takes an empty line as yes and EOF as no; neither may become the answer."""
    ran = []

    def asks(args):
        try:
            input("  Mine this directory now? [Y/n] ")
        except EOFError:
            ran.append("eof")
        except Exception:
            ran.append("exception")
        ran.append("mined")

    code, out = _run(_argv("init", "--json"), monkeypatch, capsys, "cmd_init", asks)
    assert code == 64 and ran == []
    assert "Mine this directory now?" in json.loads(out.out)["error"]


def test_input_is_restored_after_an_enveloped_verb(monkeypatch, capsys):
    import builtins

    before = builtins.input
    _run(["wake-up", "--json"], monkeypatch, capsys, "cmd_wakeup", _prints_text)
    assert builtins.input is before


def test_without_json_the_prompt_reads_stdin_as_before(monkeypatch, capsys):
    import io

    got = []
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    _run(
        _argv("purge"),
        monkeypatch,
        capsys,
        "cmd_purge",
        lambda args: got.append(input("Continue? ")),
    )
    assert got == ["y"]


def test_the_prompting_verbs_are_the_ones_the_source_shows():
    """The six above, re-derived: every input() in mempalace/ by enclosing function, and the enveloped verb that
    reaches it. A new input() fails here until it is placed (or is reached only by native/exempt verbs)."""
    import ast
    import pathlib

    import mempalace

    reached_by = {
        # prompts reached by enveloped verbs
        "_maybe_run_mine_after_init": "init",
        "confirm_entities": "init",
        "get_user_approval": "init",
        "require_external_consent": "init",
        "confirm_destructive_action": "sync purge repair migrate",
        "migrate_wing_names": "migrate-wings",
        # native verbs that already refuse under --json (want_json) before asking
        "_bulk_move_confirm": None,
        "_drawer_delete_confirm": None,
        "cmd_hallway_delete": None,
        "_kg_invalidate_confirmed": None,
        # onboarding: reached by no CLI verb
        "_ask": None,
        "_ask_mode": None,
        "_ask_people": None,
        "_ask_projects": None,
        "_ask_wings": None,
        "_yn": None,
        "run_onboarding": None,
    }
    found = set()
    for f in pathlib.Path(mempalace.__file__).parent.rglob("*.py"):
        tree = ast.parse(f.read_text())
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "input":
                        found.add(fn.name)
    assert found <= set(reached_by), (
        f"an input() in an unplaced function: {sorted(found - set(reached_by))}"
    )
    verbs = {v for vs in reached_by.values() if vs for v in vs.split()}
    assert verbs == PROMPTING
    assert PROMPTING <= ENVELOPE


def test_real_init_on_a_temp_dir_stops_at_its_first_question(tmp_path, monkeypatch, capsys):
    """Not stubbed: init on a throwaway project and palace, with a terminal-like stdin holding a yes. It stops at its
    first question, reads nothing, and mines nothing."""
    import io

    project = tmp_path / "proj"
    project.mkdir()
    (project / "notes.md").write_text(
        "# Notes\n\nAlice and Bob work on the Orion project in Lisbon.\n"
    )
    stdin = io.StringIO("y\n")
    stdin.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", stdin)
    palace = tmp_path / "palace"
    code, out = _run(
        ["--palace", str(palace), "init", str(project), "--no-llm", "--json"], monkeypatch, capsys
    )
    doc = json.loads(out.out)
    assert code == 64 and doc["exit_code"] == 64 and doc["ok"] is False
    assert "asked" in doc["error"] and "--yes" in doc["error"]
    assert stdin.read() == "y\n"
    assert not (palace / "chroma.sqlite3").exists()


# Review of #723: short aliases where a parser owns the long flag; positional text never switches the format;
# update keeps its native JSON.
@pytest.mark.parametrize(
    "argv, flag",
    [
        (["logstream", "list", "-j"], "json"),
        (["audit", "-j"], "json"),
        (["audit", "-q"], "quiet"),
    ],
    ids=["logstream-list-j", "audit-j", "audit-q"],
)
def test_a_parser_with_its_own_long_flag_also_takes_the_short_one(argv, flag):
    args = PARSER.parse_args([*argv[:-1], *_dummy_args(LEAVES[" ".join(argv[:-1])]), argv[-1]])
    assert getattr(args, flag) is True


def test_a_positional_spelled_like_the_flag_does_not_switch_to_json(tmp_path, monkeypatch, capsys):
    seen = {}

    def text(args):
        seen["json"] = args.json
        print("line one")

    (tmp_path / "--json").mkdir()
    monkeypatch.chdir(tmp_path)
    code, out = _run(["split", "--dry-run", "--", "--json"], monkeypatch, capsys, "cmd_split", text)
    assert seen == {"json": False}
    assert out.out == "line one\n"


def test_the_top_level_flag_still_reaches_a_verb_with_its_own_flag(monkeypatch, capsys):
    seen = {}

    def native(args):
        seen["json"], seen["quiet"] = args.json, args.quiet
        print(json.dumps({"ok": True}))

    code, out = _run(["--json", "-q", "status"], monkeypatch, capsys, "cmd_status", native)
    assert seen == {"json": True, "quiet": True}


@pytest.mark.parametrize("action", ["configure", "check", "plan"])
def test_update_keeps_its_native_json(action, monkeypatch, capsys):
    def native(args):
        print(json.dumps({"action": args.update_action}))

    code, out = _run(_argv(f"update {action}", "--json"), monkeypatch, capsys, "cmd_update", native)
    assert json.loads(out.out) == {"action": action}
