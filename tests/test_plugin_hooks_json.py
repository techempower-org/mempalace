"""The Claude plugin's hooks.json must not repeat a key.

A JSON loader keeps the last of a repeated key and drops the others without
a word, so a copy-pasted event block can hide behind the one that wins. A
plain ``json.load`` cannot see this, so the test reads the key pairs itself.
"""

import json
from collections import Counter
from pathlib import Path

HOOKS_JSON = Path(__file__).resolve().parents[1] / ".claude-plugin" / "hooks" / "hooks.json"


def _refuse_duplicate_keys(pairs):
    counts = Counter(key for key, _ in pairs)
    dupes = sorted(key for key, n in counts.items() if n > 1)
    if dupes:
        raise AssertionError(f"duplicate JSON key(s): {dupes}")
    return dict(pairs)


def test_hooks_json_has_no_duplicate_key():
    text = HOOKS_JSON.read_text(encoding="utf-8")
    json.loads(text, object_pairs_hook=_refuse_duplicate_keys)


def test_duplicate_key_check_catches_a_repeated_key():
    try:
        json.loads('{"a": {"b": 1, "b": 2}}', object_pairs_hook=_refuse_duplicate_keys)
    except AssertionError as exc:
        assert "b" in str(exc)
    else:
        raise AssertionError("a repeated key was not detected")


def test_session_end_hook_registered_once():
    hooks = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))["hooks"]
    commands = [h["command"] for entry in hooks["SessionEnd"] for h in entry["hooks"]]
    assert len(commands) == 1
    assert commands[0].endswith("mempal-session-end-hook.sh\"")
