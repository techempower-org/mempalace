"""A byte-array key in a mined Claude Code transcript is stored redacted (#746 through the convo miner).

2026-12-19/20: 34 drawers mined from Claude Code transcripts were stored with a key written as a byte-array
literal, before #746 taught the redactor that shape. #746's own tests call ``redact`` directly; these hold the
whole convo-mining path to it: a fake ``.jsonl`` session goes through ``mine_convos`` into a fresh palace, and
every stored drawer is read back. The key's text appears in no drawer, its placeholder does, and its name stays
readable (the positive control that the key's turn was mined at all). Fake keys are built at run time.
"""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

from mempalace import palace
from mempalace import redact as R
from mempalace.convo_miner import mine_convos


def _key(n: int = 32) -> bytes:
    while True:
        b = secrets.token_bytes(n)
        if len(set(b)) >= 8:
            return b


def _hex(b: bytes) -> str:
    return ", ".join(f"0x{x:02x}" for x in b)


def _dec(b: bytes) -> str:
    return ", ".join(str(x) for x in b)


def _ts(i: int) -> str:
    return f"2026-12-20T10:{i // 60:02d}:{i % 60:02d}Z"


def _session(path: Path, rust_line: str, json_line: str) -> None:
    """A fake session: ordinary turns around one tool result holding a Rust key and one assistant
    turn quoting a JSON key, as the 12-19/20 transcripts did."""
    lines = []
    t = 0
    for i in range(6):
        t += 5
        lines.append(
            {
                "type": "user",
                "timestamp": _ts(t),
                "message": {
                    "content": f"Question {i}: how does the mesh firmware part {i} start up?"
                },
            }
        )
        lines.append(
            {
                "type": "assistant",
                "timestamp": _ts(t + 1),
                "message": {
                    "content": f"Answer {i}: part {i} reads its config, then joins the mesh."
                },
            }
        )
        if i == 2:
            lines.append(
                {
                    "type": "assistant",
                    "timestamp": _ts(t + 2),
                    "message": {
                        "content": [
                            {"type": "text", "text": "Reading the firmware constants."},
                            {
                                "type": "tool_use",
                                "id": "toolu_fw",
                                # Bash: a Read result is left out of a non-verbatim mine
                                "name": "Bash",
                                "input": {"command": "cat src/keys.rs"},
                            },
                        ]
                    },
                }
            )
            lines.append(
                {
                    "type": "user",
                    "timestamp": _ts(t + 3),
                    "message": {
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_fw",
                                "content": f"// mesh constants\n{rust_line}\npub const RETRIES: u8 = 3;",
                            },
                        ]
                    },
                }
            )
        if i == 4:
            lines.append(
                {
                    "type": "assistant",
                    "timestamp": _ts(t + 2),
                    "message": {
                        "content": f"The provisioning file carries it too:\n{json_line}\nso both copies must change."
                    },
                }
            )
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def _windows(b: bytes, fmt, width: int = 4):
    """Every run of ``width`` consecutive elements as the literal wrote them: none may survive."""
    return [fmt(b[i : i + width]) for i in range(len(b) - width + 1)]


def _stored_documents(palace_path: Path) -> list[str]:
    # The resolver mine_convos writes through: the configured backend and collection name.
    col = palace.get_collection(str(palace_path), create=False)
    return col.get(include=["documents"])["documents"]


def test_a_mined_transcript_stores_no_byte_array_key(tmp_path):
    rust_key, json_key = _key(), _key(16)
    rust_arr = f"[{_hex(rust_key)}]"
    json_arr = f"[{_dec(json_key)}]"
    assert R.redact(rust_arr) == rust_arr, (
        "precondition: the array alone is not a key, its name makes it one"
    )
    rust_line = f"pub const GROUP_KEY: [u8; 32] = {rust_arr};"
    json_line = f'{{"signingKey": {json_arr}}}'

    convos = tmp_path / "convos"
    convos.mkdir()
    _session(convos / "session.jsonl", rust_line, json_line)
    palace_path = tmp_path / "palace"
    mine_convos(str(convos), str(palace_path), wing="test_bytes")

    docs = _stored_documents(palace_path)
    assert docs, "the session was mined into drawers"
    text = "\n".join(docs)

    # positive control: the key's turns were mined, names kept
    assert "GROUP_KEY" in text
    assert "signingKey" in text
    # the placeholders the redactor writes for exactly these arrays
    assert R._placeholder("bytes", rust_arr) in text
    assert R._placeholder("bytes", json_arr) in text
    # and no four consecutive elements of either key, in any drawer
    leaked = [w for w in _windows(rust_key, _hex) + _windows(json_key, _dec) if w in text]
    assert not leaked, f"{len(leaked)} runs of key elements stored raw"


def test_the_same_session_with_an_unnamed_array_keeps_it(tmp_path):
    """Control: the rule is the name. A byte array whose name is not a key name is stored as written,
    so the test above is red for the key, not for every array."""
    pixels = _key()
    arr = f"[{_hex(pixels)}]"
    convos = tmp_path / "convos"
    convos.mkdir()
    _session(
        convos / "session.jsonl",
        f"pub const SPLASH_PIXELS: [u8; 32] = {arr};",
        '{"palette": [1, 2, 3]}',
    )
    palace_path = tmp_path / "palace"
    mine_convos(str(convos), str(palace_path), wing="test_bytes")

    text = "\n".join(_stored_documents(palace_path))
    assert arr in text
    assert not re.search(r"\[redacted bytes", text)
