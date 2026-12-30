"""`mempalace sweep --wing` (tooling-friction row L968, 2026-12-23).

A sweep had no wing: its drawers carried no ``wing`` metadata, so every one of them was filed under the backend's
fallback wing ``general`` (88cd5146: 67441 drawers that belonged in ``dreamteam``, moved back with a 67k-PATCH
afterwards). The sweep now takes a wing, and without one it uses the wing the Stop-hook ingest gives the same
transcript (``hooks_cli._ingest_wing``): the session's project, with a subagent's transcript and a worktree's folded
into it. A transcript that names no project is filed under its directory's name (mp#830 review).
"""

import argparse
import json
import os
from unittest.mock import patch

import pytest

from mempalace import cli, service
from mempalace.palace import get_collection
from mempalace.sweeper import sweep, sweep_directory
from mempalace.write_routing import WriteRoutingPolicy  # noqa: F401  (route helper below builds on it)


def _record(uuid, text="hello"):
    return {
        "type": "user",
        "timestamp": "2026-04-18T10:00:05Z",
        "sessionId": f"s-{uuid}",
        "uuid": uuid,
        "message": {"role": "user", "content": text},
    }


def _transcript(directory, name="session.jsonl", uuid="u-1"):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps(_record(uuid)) + "\n", encoding="utf-8")
    return path


def _wings(palace):
    col = get_collection(str(palace), create=False)
    return sorted({m.get("wing") for m in col.get(include=["metadatas"])["metadatas"]}, key=str)


def test_an_explicit_wing_is_filed_normalized(tmp_path):
    path = _transcript(tmp_path / "anything")
    palace = tmp_path / "palace"
    sweep(str(path), str(palace), wing="Dream Team")
    assert _wings(palace) == ["dream_team"]


PROJECTS = (".claude", "projects")


@pytest.mark.parametrize(
    "parts",
    [
        PROJECTS + ("-home-u-Projects-dreamteam",),  # a session's transcript
        PROJECTS
        + ("-home-u-Projects-dreamteam", "0b1c", "subagents"),  # a subagent's, under its session
        PROJECTS
        + (
            "-home-u-Projects-dreamteam--claude-worktrees-w1",
        ),  # a worktree's, folded into its project
    ],
    ids=["session", "subagent", "worktree"],
)
def test_without_a_wing_a_claude_code_transcript_files_under_its_project(tmp_path, parts):
    from mempalace import hooks_cli

    path = _transcript(tmp_path.joinpath(*parts))
    palace = tmp_path / "palace"
    sweep(str(path), str(palace))
    assert _wings(palace) == ["dreamteam"] == [hooks_cli._ingest_wing(str(path))]


def test_without_a_wing_the_sessions_cwd_names_the_project(tmp_path):
    path = tmp_path / "notes" / "session.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({**_record("u-1"), "cwd": "/home/u/Projects/money"}) + "\n", encoding="utf-8"
    )
    palace = tmp_path / "palace"
    sweep(str(path), str(palace))
    assert _wings(palace) == ["money"]


def test_without_a_wing_a_transcript_naming_no_project_files_under_its_directory(tmp_path):
    path = _transcript(tmp_path / "notes" / "transcripts")
    palace = tmp_path / "palace"
    sweep(str(path), str(palace))
    assert _wings(palace) == ["transcripts"]


def test_a_directory_sweep_names_each_file_by_its_own_directory(tmp_path):
    root = tmp_path / "root"
    _transcript(root / "alpha", uuid="u-a")
    _transcript(root / "beta", uuid="u-b")
    palace = tmp_path / "palace"
    sweep_directory(str(root), str(palace))
    assert _wings(palace) == ["alpha", "beta"]


def test_a_directory_sweep_with_a_wing_files_every_file_there(tmp_path):
    root = tmp_path / "root"
    _transcript(root / "alpha", uuid="u-a")
    _transcript(root / "beta", uuid="u-b")
    palace = tmp_path / "palace"
    sweep_directory(str(root), str(palace), wing="money")
    assert _wings(palace) == ["money"]


@pytest.mark.parametrize("bad", ["../escape", "a/b", "x\x00y", "---", "__"])
def test_a_wing_that_is_not_a_name_is_refused_before_anything_is_written(tmp_path, bad):
    path = _transcript(tmp_path / "d")
    palace = tmp_path / "palace"
    with pytest.raises(ValueError):
        sweep(str(path), str(palace), wing=bad)
    assert not palace.exists() or get_collection(str(palace), create=False).count() == 0


@pytest.mark.parametrize("bad", ["a/b", "---"])
def test_a_directory_sweep_refuses_a_bad_wing_before_any_file(tmp_path, bad):
    # Refused once, up front: checked per file instead, it would end as 0 succeeded with a warning per file
    # (the service's directory route), not as an error.
    _transcript(tmp_path / "d")
    palace = tmp_path / "palace"
    with pytest.raises(ValueError):
        sweep_directory(str(tmp_path / "d"), str(palace), wing=bad)
    assert not palace.exists() or get_collection(str(palace), create=False).count() == 0


# ── the CLI, the daemon job and the service ──────────────────────────────


def _args(**overrides):
    values = {
        "palace": None,
        "backend": None,
        "global_backend": None,
        "daemon": False,
        "direct": False,
        "background": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _route(policy):
    import importlib.util
    import pathlib

    sibling = pathlib.Path(__file__).with_name("test_cli_write_routing.py")
    spec = importlib.util.spec_from_file_location("_sibling_cli_write_routing", sibling)
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)
    return helpers._route(policy)


def test_the_cli_takes_a_wing_flag(capsys):
    with patch("sys.argv", ["mempalace", "sweep", "--help"]), pytest.raises(SystemExit):
        cli.main()
    assert "--wing WING" in capsys.readouterr().out


def test_the_direct_route_files_under_the_flags_wing(tmp_path):
    path = _transcript(tmp_path / "d")
    palace = tmp_path / "palace"
    args = _args(palace=str(palace), target=str(path), wing="Money")
    with patch(
        "mempalace.cli._resolve_cli_write_routing_or_exit",
        return_value=_route(WriteRoutingPolicy.DIRECT),
    ):
        cli.cmd_sweep(args)
    assert _wings(palace) == ["money"]


def test_the_direct_route_files_a_directory_under_the_flags_wing(tmp_path):
    root = tmp_path / "root"
    _transcript(root / "alpha", uuid="u-a")
    _transcript(root / "beta", uuid="u-b")
    palace = tmp_path / "palace"
    args = _args(palace=str(palace), target=str(root), wing="money")
    with patch(
        "mempalace.cli._resolve_cli_write_routing_or_exit",
        return_value=_route(WriteRoutingPolicy.DIRECT),
    ):
        cli.cmd_sweep(args)
    assert _wings(palace) == ["money"]


def test_the_daemon_job_carries_the_wing_when_one_is_given(tmp_path):
    args = _args(palace=str(tmp_path / "p"), target=str(tmp_path / "s.jsonl"), wing="money")
    with (
        patch(
            "mempalace.cli._resolve_cli_write_routing_or_exit",
            return_value=_route(WriteRoutingPolicy.PREFER),
        ),
        patch("mempalace.cli._submit_daemon_cli_job") as submit,
    ):
        cli.cmd_sweep(args)
    assert submit.call_args.args[1] == {"target": str(tmp_path / "s.jsonl"), "wing": "money"}


def test_the_daemon_job_carries_no_wing_key_when_none_is_given(tmp_path):
    # No key, rather than "wing": None: the daemon then names the wing itself, and what it would make of a null is
    # not this repo's to pin.
    args = _args(palace=str(tmp_path / "p"), target=str(tmp_path / "s.jsonl"))
    with (
        patch(
            "mempalace.cli._resolve_cli_write_routing_or_exit",
            return_value=_route(WriteRoutingPolicy.PREFER),
        ),
        patch("mempalace.cli._submit_daemon_cli_job") as submit,
    ):
        cli.cmd_sweep(args)
    assert "wing" not in submit.call_args.args[1]


def test_the_service_hands_the_wing_to_the_sweep(tmp_path):
    target = tmp_path / "s.jsonl"
    target.write_text("{}\n", encoding="utf-8")
    result = {"drawers_added": 0, "drawers_already_present": 0, "drawers_skipped": 0}
    with patch("mempalace.sweeper.sweep", return_value=result) as swept:
        service.run_sweep(
            {"palace_path": str(tmp_path / "p"), "target": str(target), "wing": "money"}
        )
    assert swept.call_args.kwargs.get("wing") == "money"


def test_a_bad_wing_exits_with_an_error_not_a_traceback(tmp_path, capsys):
    path = _transcript(tmp_path / "d")
    args = _args(palace=str(tmp_path / "palace"), target=str(path), wing="../escape")
    with (
        patch(
            "mempalace.cli._resolve_cli_write_routing_or_exit",
            return_value=_route(WriteRoutingPolicy.DIRECT),
        ),
        pytest.raises(SystemExit) as exc,
    ):
        cli.cmd_sweep(args)
    assert exc.value.code == 1
    assert "wing" in capsys.readouterr().err.lower()
    assert not os.path.exists(tmp_path / "palace")
