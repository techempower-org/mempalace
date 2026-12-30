"""Schema tests for Claude plugin hook config: timeout must be bounded."""

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_CONFIG = REPO_ROOT / ".claude-plugin" / "hooks" / "hooks.json"

# Per-event hook-level timeout bounds (SECONDS): (floor, ceiling).
#
# Claude Code's hook ``timeout`` is in seconds: "Seconds before canceling", with
# a 600-second default for command hooks (https://code.claude.com/docs/en/hooks,
# the "timeout" common field and its Timeouts section, read 2026-12-26). An
# earlier note here took it for milliseconds, and the plugin shipped 30000 and
# 10000: ~8.3 h and ~2.8 h, far past the 600 s default the bounds exist to
# undercut (#1465). These are upstream's seconds-scale bounds again.
#
# Stop is fire-and-forget for the mine subprocess (palace-daemon detaches),
# but the daemon also handles _save_diary synchronously which touches
# postgres. 10..30 s is generous for that work without leaving room for
# runaway hangs to freeze the session.
#
# PreCompact runs the daemon's mine path synchronously; 30 s bounds the worst
# case (upstream allows up to 90 s for its inline subprocess invocation).
#
# SessionStart is a cheap warmup ping — a few seconds is plenty.
#
# SessionEnd backgrounds all of its work in the shell wrapper — the foreground
# only forks the detached child and returns near-instantly — so its timeout is
# a generous backstop on a near-instant operation, not a synchronous-work bound
# like Stop/PreCompact. A bound is still required (#1465) so a wedged fork can
# never fall back to the 600s command default.
EVENT_TIMEOUT_BOUNDS: dict[str, tuple[int, int]] = {
    "SessionStart": (1, 10),
    "Stop": (10, 30),
    "SessionEnd": (5, 30),
    "PreCompact": (10, 90),
    "PostCompact": (5, 30),
}

# No Claude Code hook may wait longer than the command default it is meant to undercut.
CLAUDE_HOOK_TIMEOUT_MAX_S = 600


@pytest.fixture(scope="module")
def hook_config() -> dict:
    return json.loads(HOOK_CONFIG.read_text(encoding="utf-8"))


@pytest.mark.parametrize("event", sorted(EVENT_TIMEOUT_BOUNDS))
def test_plugin_hook_timeout_within_bounds(hook_config: dict, event: str) -> None:
    """Each declared plugin hook must declare a positive bounded timeout (#1465).

    Without ``timeout``, Claude Code falls back to the 600s command default
    and a hung ``mempalace hook run`` freezes the interactive session for
    up to ten minutes before being canceled.
    """
    floor, ceiling = EVENT_TIMEOUT_BOUNDS[event]
    assert event in hook_config.get("hooks", {}), f"missing event {event!r} in hook config"
    entries = hook_config["hooks"][event]
    assert isinstance(entries, list), f"{event} entries must be a list"
    if not entries:
        # An empty list is the deliberate "disabled" representation —
        # 3e26bd56 disabled SessionStart because it deadlocked Claude Code
        # cold-starts. The event key must stay present (schema intact);
        # bounds apply only to declared entries.
        return
    # Pin cardinality: the plugin config intentionally declares exactly one
    # command per event. A duplicate entry would silently double-fire the
    # hook and pass per-hook bounds, so cardinality drift must fail loudly.
    assert len(entries) == 1, (
        f"{event} expected exactly one entry, found {len(entries)}; "
        "duplicate entries would double-fire the hook"
    )
    for entry in entries:
        sub_hooks = entry.get("hooks")
        assert isinstance(sub_hooks, list) and sub_hooks, (
            f"{event} entry missing non-empty 'hooks' array"
        )
        assert len(sub_hooks) == 1, (
            f"{event} entry expected exactly one hook command, found {len(sub_hooks)}"
        )
        for hook in sub_hooks:
            assert hook.get("type") == "command", (
                f"unexpected hook type for {event}: {hook.get('type')!r}"
            )
            assert "timeout" in hook, f"{event} hook missing 'timeout' key"
            timeout = hook["timeout"]
            # bool subclasses int, so reject it explicitly: True == 1 must fail.
            is_real_int = isinstance(timeout, int) and not isinstance(timeout, bool)
            assert is_real_int and floor <= timeout <= ceiling, (
                f"{event} hook timeout must be an int in [{floor}, {ceiling}]s; got {timeout!r}"
            )


def test_no_unbounded_events_in_plugin_config(hook_config: dict) -> None:
    """No plugin hook event may ship without an explicit bounds entry.

    Adding a new event (SessionStart, PreToolUse, etc.) to
    ``.claude-plugin/hooks/hooks.json`` without registering bounds in
    ``EVENT_TIMEOUT_BOUNDS`` would silently fall back to the 600s
    Claude Code command default and re-introduce the regression.
    """
    declared_events = set(hook_config.get("hooks", {}).keys())
    bounded_events = set(EVENT_TIMEOUT_BOUNDS)
    unbounded = declared_events - bounded_events
    assert not unbounded, (
        f"plugin hook events without timeout bounds: {sorted(unbounded)}. "
        "Add a (floor, ceiling) entry to EVENT_TIMEOUT_BOUNDS in this test "
        "after deciding the worst-case freeze the event can tolerate."
    )


def _every_timeout(text: str) -> list:
    """Every ``timeout`` value in ``text``, a repeated key's included (``json.loads`` keeps only the last)."""
    found: list = []

    def _pairs(pairs):
        found.extend(value for key, value in pairs if key == "timeout")
        return dict(pairs)

    json.loads(text, object_pairs_hook=_pairs)
    return found


def test_every_claude_hook_timeout_is_in_seconds() -> None:
    """Pins the unit: Claude Code reads ``timeout`` as seconds, so a millisecond-style
    number (30000 = ~8.3 h) is caught wherever it sits, under any event, bounded or not."""
    timeouts = _every_timeout(HOOK_CONFIG.read_text(encoding="utf-8"))
    assert timeouts, "no hook timeout found: the check would pass on nothing"
    too_long = [
        t
        for t in timeouts
        if not (isinstance(t, (int, float)) and not isinstance(t, bool))
        or not 0 < t <= CLAUDE_HOOK_TIMEOUT_MAX_S
    ]
    assert not too_long, (
        f"hook timeouts must be seconds in (0, {CLAUDE_HOOK_TIMEOUT_MAX_S}]; got {too_long} "
        "(Claude Code's timeout is in seconds, not milliseconds)"
    )


def test_the_timeout_scan_sees_a_millisecond_value() -> None:
    """Positive control: the scan finds a nested and a duplicated timeout."""
    text = '{"a": {"timeout": 10, "b": [{"timeout": 30000}]}, "a": {"timeout": 5}}'
    assert sorted(_every_timeout(text)) == [5, 10, 30000]


def test_session_end_hook_uses_background_wrapper(hook_config: dict) -> None:
    """Claude SessionEnd should use the backgrounding wrapper, not PreCompact."""
    events = hook_config.get("hooks", {})

    assert "SessionEnd" in events
    assert "PreCompact" in events
    assert events["SessionEnd"] != events["PreCompact"]

    commands = [
        hook["command"]
        for entry in events["SessionEnd"]
        for hook in entry.get("hooks", [])
        if hook.get("type") == "command"
    ]

    assert any("mempal-session-end-hook.sh" in command for command in commands)
    assert not any("mempal-precompact-hook.sh" in command for command in commands)


def test_plugin_hook_events_declared_once() -> None:
    """No event key appears twice in hooks.json (#583).

    ``json.loads`` keeps only the last duplicate key, so a repeated
    ``"SessionEnd"`` block is invisible to the fixture above and to Claude
    Code alike; it only rots. Parse with a hook that sees every pair.
    """
    duplicates = _duplicate_keys(HOOK_CONFIG.read_text(encoding="utf-8"))
    assert not duplicates, f"duplicate keys in {HOOK_CONFIG.name}: {duplicates}"


def _duplicate_keys(text: str) -> list[str]:
    """Every key that repeats within one JSON object of ``text``, at any depth, in parse order."""
    duplicates: list[str] = []

    def _no_dupes(pairs):
        seen = set()
        for key, _ in pairs:
            if key in seen:
                duplicates.append(key)
            seen.add(key)
        return dict(pairs)

    json.loads(text, object_pairs_hook=_no_dupes)
    return duplicates


def test_the_duplicate_check_sees_a_duplicate() -> None:
    """Positive control: the check above passes on a clean file only if it can fail on a dirty one."""
    assert _duplicate_keys('{"a": 1, "b": {"c": 1, "c": 2}, "a": 3}') == ["c", "a"]
    assert _duplicate_keys('{"a": 1, "b": {"c": 1}}') == []
