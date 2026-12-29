#!/usr/bin/env python3
"""
normalize.py — Convert any chat export format to MemPalace transcript format.

Supported:
    - Plain text with > markers (pass through)
    - Claude.ai JSON export
    - ChatGPT conversations.json (a single conversation, or the top-level
      array of them that a real data export ships)
    - Claude Code JSONL (with tool_use/tool_result block capture)
    - OpenAI Codex CLI JSONL
    - Gemini CLI JSONL (~/.gemini/tmp/<project_hash>/chats/session-*.jsonl)
    - Pi agent JSONL
    - Gemini CLI / Google AI Studio JSON sessions (contents / messages / flat list)
    - Continue.dev session JSON (~/.continue/sessions/*.json)
    - Slack JSON export
    - Plain text (pass through for paragraph chunking)

No API key. No internet. Everything local.
"""

import errno
import contextvars
import json
import os
import re
import stat
from pathlib import Path
from typing import Optional
from contextlib import contextmanager

from .compressed_source import is_compressed, logical_source, open_decompressed


class UnparsedCodexTranscriptError(ValueError):
    """A recognized Codex rollout did not yield a supported conversation."""


# Provenance footer appended to Slack transcript output so downstream consumers
# know the speaker roles are positionally assigned, not verified.
_SLACK_PROVENANCE_FOOTER = (
    "\n[source: slack-export | multi-party chat — speaker roles are positional, not verified]"
)


# ─── Noise stripping ─────────────────────────────────────────────────────
# Claude Code and other tools inject system tags, hook output, and UI chrome
# into transcripts. These waste drawer space and pollute search results.
#
# Verbatim is sacred — every pattern here is anchored to line boundaries and
# refuses to cross blank lines, so a stray unclosed tag in one message can
# never eat content from neighboring messages. When in doubt, leave text
# alone.

_NOISE_TAGS = (
    "system-reminder",
    "command-message",
    "command-name",
    "task-notification",
    "user-prompt-submit-hook",
    "hook_output",
)


def _tag_pattern(name: str) -> "re.Pattern[str]":
    # Opening tag must begin a line (optionally after a `> ` blockquote marker,
    # since _messages_to_transcript prefixes lines with `> `). Body is lazy but
    # forbidden from crossing a blank line, so a dangling open tag can't span
    # multiple messages. Closing tag eats optional trailing whitespace + newline.
    return re.compile(
        rf"(?m)^(?:> )?<{name}(?:\s[^>]*)?>" rf"(?:(?!\n\s*\n)[\s\S])*?" rf"</{name}>[ \t]*\n?"
    )


_NOISE_TAG_PATTERNS = [_tag_pattern(t) for t in _NOISE_TAGS]

# Strings that identify an entire noise line when found at its start.
# Matched case-sensitively and anchored to line-start so user prose mentioning
# e.g. "current time:" in a sentence is untouched.
_NOISE_LINE_PREFIXES = (
    "CURRENT TIME:",
    "VERIFIED FACTS (do not contradict)",
    "AGENT SPECIALIZATION:",
    "Checking verified facts...",
    "Injecting timestamp...",
    "Starting background pipeline...",
    "Checking emotional weights...",
    "Auto-save reminder...",
    "Checking pipeline...",
    "MemPalace auto-save checkpoint.",
)

_NOISE_LINE_PATTERNS = [
    re.compile(rf"(?m)^(?:> )?{re.escape(p)}.*\n?") for p in _NOISE_LINE_PREFIXES
]

# Claude Code TUI hook-run chrome, e.g. "Ran 2 Stop hook", "Ran 1 PreCompact hook".
# Line-anchored, case-sensitive, explicit hook names — prose like
# "our CI has a stop hook" stays intact.
_HOOK_LINE_RE = re.compile(
    r"(?m)^(?:> )?Ran \d+ (?:Stop|PreCompact|PreToolUse|PostToolUse|UserPromptSubmit|Notification|SessionStart|SessionEnd) hook[s]?.*\n?"
)

# "… +N lines" collapsed-output marker, line-anchored.
_COLLAPSED_LINES_RE = re.compile(r"(?m)^(?:> )?…\s*\+\d+ lines.*\n?")


def strip_noise(text: str, verbatim: bool = False) -> str:
    """Remove system tags, hook output, and Claude Code UI chrome from text.

    All patterns are line-anchored. User prose that happens to mention these
    strings inline (e.g., documenting them) is preserved verbatim.

    When ``verbatim=True``, returns ``text`` unchanged (system tags / hook
    chrome / collapsed-output markers are real transcript content for
    callers who want a full record).
    """
    if verbatim:
        return text
    for pat in _NOISE_TAG_PATTERNS:
        text = pat.sub("", text)
    for pat in _NOISE_LINE_PATTERNS:
        text = pat.sub("", text)
    text = _HOOK_LINE_RE.sub("", text)
    text = _COLLAPSED_LINES_RE.sub("", text)
    # Strip the Claude Code collapsed-output chrome "[N tokens] (ctrl+o to expand)".
    # Narrow shape — a bare "(ctrl+o to expand)" in user prose stays intact.
    text = re.sub(r"\s*\[\d+\s+tokens?\]\s*\(ctrl\+o to expand\)", "", text)
    # Collapse runs of blank lines created by the removals
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    return text.strip()


# A Claude Code ``.jsonl`` is streamed line by line, so the whole-file cap
# does not apply to it; this bound only stops a runaway file. Long-lived lead
# sessions pass 500 MB (601 MB on familiar, 2026-11-04) and were skipped whole.
JSONL_STREAM_MAX_BYTES = 4 * 1024 * 1024 * 1024
TRANSCRIPT_MAX_BYTES = 500 * 1024 * 1024


def _open_transcript_file(filepath: str, max_bytes: int, binary: bool = False):
    """Open a transcript source with the checks every reader needs: no
    symlinks, regular files only (a FIFO fails instead of hanging), at most
    ``max_bytes``, BOM-tolerant text. Raises IOError("Could not read ...").

    ``binary=True`` returns the same checked file opened ``rb`` (the
    incremental reader, :mod:`mempalace.jsonl_checkpoint`, seeks by byte).
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if os.path.islink(filepath):
        raise IOError(f"Could not read {filepath}: symlinked files are skipped")
    fd = -1
    try:
        try:
            fd = os.open(filepath, flags)
        except OSError as exc:
            if exc.errno != errno.EAGAIN or not stat.S_ISREG(os.lstat(filepath).st_mode):
                raise
            fd = os.open(filepath, flags & ~getattr(os, "O_NONBLOCK", 0))
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise IOError("not a regular file")
        if file_stat.st_size > max_bytes:
            raise IOError(f"file too large ({file_stat.st_size // (1024 * 1024)} MB)")
        if is_compressed(filepath):
            # A session transcript moved to .zst: the same bytes, decompressed, under the same bound. A stream that
            # cannot be read in full raises CompressedSourceError, which is not an IOError: see compressed_source.
            f = os.fdopen(fd, "rb")
            fd = -1
            return open_decompressed(f, filepath, max_bytes, binary)
        if binary:
            f = os.fdopen(fd, "rb")
        else:
            f = os.fdopen(fd, "r", encoding="utf-8-sig", errors="replace")
        fd = -1
        return f
    except OSError as e:
        raise IOError(f"Could not read {filepath}: {e}") from e
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass


def _read_transcript_file(filepath: str) -> str:
    """Read a transcript source file with the same safety checks normalize()
    and normalize_conversations() both need: no symlinks, regular files only,
    size-capped, BOM-tolerant.
    """
    with _open_transcript_file(filepath, TRANSCRIPT_MAX_BYTES) as f:
        return f.read()


def normalize(filepath: str, verbatim: bool = False) -> str:
    """
    Load a file and normalize to transcript format if it's a chat export.
    Plain text files pass through unchanged.

    When ``verbatim=True``, the Claude Code JSONL parser preserves system
    tags, hook output, and full tool input/output (no head/tail collapse,
    no byte caps, no Read/Edit/Write omission). Other transcript formats
    are already verbatim — the flag is a no-op for them.
    """
    content = _read_transcript_file(filepath)

    if not content.strip():
        return content

    # Already has > markers — pass through unchanged.
    lines = content.split("\n")
    if sum(1 for line in lines if line.strip().startswith(">")) >= 3:
        return content

    # Try JSON normalization. strip_noise is applied inside the Claude Code
    # JSONL parser (the only format that injects system tags/hook chrome);
    # other formats pass through verbatim.
    ext = Path(logical_source(filepath)).suffix.lower()
    if ext in (".json", ".jsonl") or content.strip()[:1] in ("{", "["):
        normalized = _try_normalize_json(content, verbatim=verbatim)
        if normalized:
            return normalized

    return content


def normalize_conversations(filepath: str, verbatim: bool = False) -> list:
    """Like normalize(), but keeps each conversation in a bundle export as a
    separate string instead of joining them into one.

    A Claude.ai privacy export packs every conversation into a single JSON
    file, and normalize() joins them with "\\n\\n".join(...) into one blob.
    That collapses conversation boundaries, so content-hash dedup keyed on
    the whole file breaks the moment the bundle is re-exported with one new
    conversation added — the file-level hash changes even though none of
    the existing conversations did. This returns the pieces un-joined so
    callers can hash and dedup per conversation instead.

    A ChatGPT data export is a bundle for the same reason: its
    ``conversations.json`` is an array of conversations, so it splits per
    conversation too.

    Non-bundle formats (a single Claude Code session, plain text, ...)
    always normalize to one conversation, so this returns a one-element
    list for those — identical dedup granularity to before.
    """
    # Stream a .jsonl before the whole-file read (Lcstyle, #412): peak memory
    # follows the parsed messages, not 4x the file plus a split copy.
    # _try_normalize_json_split tries the Claude Code parser FIRST, so a
    # streamed result is exactly what the eager path would have returned, and
    # None falls through to that path untouched (which keeps its 500 MB cap).
    # The open carries the same guards as the eager read, with the larger
    # streaming bound.
    if Path(logical_source(filepath)).suffix.lower() == ".jsonl":
        try:
            with _open_transcript_file(filepath, JSONL_STREAM_MAX_BYTES) as _fh:
                _streamed = _try_claude_code_jsonl_lines(_fh, verbatim=verbatim)
        except (IOError, OSError):
            _streamed = None
        if _streamed:
            return [_streamed]

    content = _read_transcript_file(filepath)

    if not content.strip():
        return []

    lines = content.split("\n")
    if sum(1 for line in lines if line.strip().startswith(">")) >= 3:
        return [content]

    ext = Path(logical_source(filepath)).suffix.lower()
    if ext in (".json", ".jsonl") or content.strip()[:1] in ("{", "["):
        split = _try_normalize_json_split(content, verbatim=verbatim)
        if split:
            return split

    return [content]


def _try_normalize_json(content: str, verbatim: bool = False) -> Optional[str]:
    """Try all known JSON chat schemas, joining a multi-conversation bundle
    into one string. See ``_try_normalize_json_split`` for the unjoined form.
    """
    split = _try_normalize_json_split(content, verbatim=verbatim)
    if split is None:
        return None
    return "\n\n".join(split)


def _try_normalize_json_split(content: str, verbatim: bool = False) -> Optional[list]:
    """Try all known JSON chat schemas, returning each conversation found as
    a separate list entry (bundle formats) or a single-element list.

    Only the Claude Code JSONL path consumes ``verbatim``; the other
    schemas (Codex, Gemini, claude.ai, ChatGPT, Slack) don't truncate.
    """

    normalized = _try_claude_code_jsonl(content, verbatim=verbatim)
    if normalized:
        return [normalized]

    normalized = _try_codex_jsonl(content)
    if normalized:
        return [normalized]

    # A recognized rollout must never become raw JSON text just because its
    # conversation schema changed (or its first turn is still incomplete).
    # Keep this outside the parser so additional supported schemas can return
    # normally without changing the fallback boundary.
    for line in content.splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and entry.get("type") == "session_meta":
            raise UnparsedCodexTranscriptError(
                "Codex rollout contains no complete supported conversation; "
                "refusing raw JSON fallback"
            )

    normalized = _try_gemini_jsonl(content)
    if normalized:
        return [normalized]

    normalized = _try_pi_jsonl(content)
    if normalized:
        return [normalized]

    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None

    normalized = _try_gemini_json(data)
    if normalized:
        return [normalized]

    split = _try_claude_ai_json_split(data)
    if split:
        return split

    split = _try_chatgpt_export_json_split(data)
    if split:
        return split

    for parser in (_try_chatgpt_json, _try_continue_json, _try_slack_json):
        normalized = parser(data)
        if normalized:
            return [normalized]

    return None


def _try_claude_code_jsonl(content: str, verbatim: bool = False) -> Optional[str]:
    """Claude Code JSONL sessions."""
    # The line-iterator form, so the streaming and string callers run the
    # same logic.
    return _try_claude_code_jsonl_lines(content.strip().split("\n"), verbatim=verbatim)


def _try_claude_code_jsonl_lines(line_iter, verbatim: bool = False) -> Optional[str]:
    """Claude Code JSONL sessions, from any iterable of lines.

    Feeding it an open file avoids holding the whole transcript (and a second
    split copy). The parse itself is :class:`_ClaudeCodeFold`, a left fold
    over the lines, so the incremental reader can resume it at a line.
    """
    fold = _ClaudeCodeFold(verbatim=verbatim)
    for line in line_iter:
        fold.feed(line)
    return fold.result()


class _ClaudeCodeFold:
    """The Claude Code JSONL parse as a left fold over lines.

    The whole state between two lines is ``messages`` (a list of
    ``(role, text)`` tuples), ``tool_use_map`` (tool_use_id -> tool name) and
    ``harness`` (the indexes in ``messages`` of the user turns the harness
    wrote: a compaction summary, a skill's or command's body):
    nothing else carries from one line to the next. That is what lets
    :mod:`mempalace.jsonl_checkpoint` store the state at a line boundary and
    resume there with the result a full parse would give. Any new state a
    parser change adds has to live on this object, or a resumed parse
    diverges from a full one (the checkpoint is keyed to this file's bytes,
    so an edit here already invalidates every stored state).
    """

    __slots__ = ("verbatim", "messages", "tool_use_map", "harness")

    def __init__(self, verbatim: bool = False, messages=None, tool_use_map=None, harness=()):
        self.verbatim = verbatim
        self.messages = messages if messages is not None else []
        self.tool_use_map = tool_use_map if tool_use_map is not None else {}
        self.harness = set(harness)

    def copy(self) -> "_ClaudeCodeFold":
        # Messages are immutable tuples and the fold only appends or replaces
        # the last one, so a shallow copy is independent of the original.
        return _ClaudeCodeFold(
            self.verbatim, list(self.messages), dict(self.tool_use_map), self.harness
        )

    def feed(self, line) -> None:
        line = line.strip()
        if not line:
            return
        verbatim = self.verbatim
        messages = self.messages
        tool_use_map = self.tool_use_map
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(entry, dict):
            return
        msg_type = entry.get("type", "")
        message = entry.get("message", {})
        if not isinstance(message, dict):
            return
        msg_content = message.get("content", "")

        # Build tool_use_map from assistant messages
        if msg_type == "assistant" and isinstance(msg_content, list):
            for block in msg_content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tool_id = block.get("id", "")
                    if tool_id:
                        tool_use_map[tool_id] = block.get("name", "Unknown")

        if msg_type in ("human", "user"):
            # Check if this message is tool_results only (no user text)
            is_tool_only = isinstance(msg_content, list) and all(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in msg_content
            )
            text = _extract_content(msg_content, tool_use_map=tool_use_map, verbatim=verbatim)
            # Strip Claude Code system-injected noise per message, never across
            # message boundaries — prevents span-eating.
            if text:
                text = strip_noise(text, verbatim=verbatim)
            if text:
                if is_tool_only and messages and messages[-1][0] == "assistant":
                    # Append tool results to the previous assistant message
                    prev_role, prev_text = messages[-1]
                    messages[-1] = (prev_role, prev_text + "\n" + text)
                elif not is_tool_only:
                    if entry.get("isMeta") or entry.get("isCompactSummary"):
                        self.harness.add(len(messages))
                    messages.append(("user", text))
        elif msg_type == "assistant":
            text = _extract_content(msg_content, tool_use_map=tool_use_map, verbatim=verbatim)
            if text:
                text = strip_noise(text, verbatim=verbatim)
            if text:
                # If previous message is also assistant (multi-turn tool loop),
                # merge into the same assistant turn
                if messages and messages[-1][0] == "assistant":
                    prev_role, prev_text = messages[-1]
                    messages[-1] = (prev_role, prev_text + "\n" + text)
                else:
                    messages.append(("assistant", text))

    def result(self) -> Optional[str]:
        if len(self.messages) >= 2:
            return _messages_to_transcript(self.messages, harness=self.harness)
        return None


def _try_codex_jsonl(content: str) -> Optional[str]:
    """OpenAI Codex CLI sessions (~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl).

    Uses only event_msg entries (user_message / agent_message) which represent
    the canonical conversation turns. response_item entries are skipped because
    they include synthetic context injections and duplicate the real messages.
    """
    lines = [line.strip() for line in content.strip().split("\n") if line.strip()]
    messages = []
    has_session_meta = False
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue

        entry_type = entry.get("type", "")
        if entry_type == "session_meta":
            has_session_meta = True
            continue

        if entry_type != "event_msg":
            continue

        payload = entry.get("payload", {})
        if not isinstance(payload, dict):
            continue

        payload_type = payload.get("type", "")
        msg = payload.get("message")
        if not isinstance(msg, str):
            continue
        text = msg.strip()
        if not text:
            continue

        if payload_type == "user_message":
            messages.append(("user", text))
        elif payload_type == "agent_message":
            messages.append(("assistant", text))

    if len(messages) >= 2 and has_session_meta:
        return _messages_to_transcript(messages)
    return None


def _try_gemini_jsonl(content: str) -> Optional[str]:
    """Gemini CLI sessions (~/.gemini/tmp/<project_hash>/chats/session-*.jsonl).

    Schema (per google-gemini/gemini-cli#15292): a session_metadata record
    on the first line, then a stream of ``{"type": "user", "content":
    [{"text": "..."}]}`` and ``{"type": "gemini", "content": [...]}``
    records, with optional ``message_update`` records carrying token
    counts only.

    Detection requires a ``session_metadata`` record so this parser does
    not false-positive against Claude Code or Codex JSONL passed through
    the dispatch chain. Any ``user``/``gemini`` lines that appear before
    ``session_metadata`` are discarded — they are treated as preamble
    noise, not conversational turns. ``message_update`` entries are
    skipped — they have no message text. Multiple text blocks within a
    single message's content array are concatenated in order, separated
    by newlines.
    """
    lines = [line.strip() for line in content.strip().split("\n") if line.strip()]
    messages = []
    has_session_metadata = False
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue

        entry_type = entry.get("type", "")
        if entry_type == "session_metadata":
            has_session_metadata = True
            continue

        # Discard everything (including user/gemini turns) until the
        # session_metadata sentinel has been seen.
        if not has_session_metadata:
            continue

        if entry_type not in ("user", "gemini"):
            # Skips message_update, system events, anything else.
            continue

        content_blocks = entry.get("content", [])
        if not isinstance(content_blocks, list):
            continue

        parts = []
        for block in content_blocks:
            if not isinstance(block, dict):
                continue
            text = block.get("text", "")
            if isinstance(text, str) and text.strip():
                parts.append(text)
        if not parts:
            continue
        joined = "\n".join(parts)

        if entry_type == "user":
            messages.append(("user", joined))
        else:  # "gemini"
            messages.append(("assistant", joined))

    if len(messages) >= 2 and has_session_metadata:
        return _messages_to_transcript(messages)
    return None


def _try_pi_jsonl(content: str) -> Optional[str]:
    """Pi agent sessions (~/.config/pi/agent/sessions/{cwd}/{timestamp}_{uuid}.jsonl).

    Pi stores sessions as JSONL with a tree-structured message history.
    User messages have role "user" with content as string or [{type, text}] blocks.
    Assistant messages have role "assistant" with content as [{type, text}] blocks
    (may also include "thinking" blocks which are skipped by _extract_content).
    Tool results (role "toolResult") are skipped — operational, not conversation.

    Format documented at github.com/badlogic/pi-mono session.md.
    """
    lines = [line.strip() for line in content.strip().split("\n") if line.strip()]
    messages = []
    has_session_header = False
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue

        entry_type = entry.get("type", "")
        if entry_type == "session" and "version" in entry:
            has_session_header = True
            continue

        if entry_type != "message":
            continue

        message = entry.get("message", {})
        if not isinstance(message, dict):
            continue

        role = message.get("role", "")
        text = _extract_content(message.get("content", ""))

        if role == "user" and text:
            messages.append(("user", text))
        elif role == "assistant" and text:
            messages.append(("assistant", text))

    if len(messages) >= 2 and has_session_header:
        return _messages_to_transcript(messages)
    return None


def _try_gemini_json(data) -> Optional[str]:
    """Gemini CLI / Google AI Studio JSON sessions.

    Handles three layouts:

    1. **Gemini API contents format** — used by Gemini CLI session files
       (``~/.gemini/sessions/*.json``):
       ``{"contents": [{"role": "user", "parts": [{"text": "..."}]}, ...]}``

    2. **Messages wrapper** — exports that wrap the conversation under a
       ``messages`` key:
       ``{"messages": [{"role": "user", "content": "..."}, {"role": "model", "content": "..."}]}``

    3. **Flat messages list** — top-level array form:
       ``[{"role": "user", "content": "..."}, {"role": "model", "content": "..."}]``

    Gemini uses ``"model"`` as the assistant role (not ``"assistant"``).
    Detection requires at least one ``role="model"`` entry to disambiguate
    from Claude/ChatGPT exports that use ``"assistant"``. This parser is
    placed *before* ``_try_claude_ai_json`` in the dispatch chain so that
    the layout-2 ``{"messages": [...]}`` wrapper does not get silently
    claimed by the Claude parser, which would drop the model turns.
    """
    contents = None

    # Layout 1: {"contents": [...]}
    if isinstance(data, dict) and "contents" in data:
        contents = data["contents"]
    # Layout 2a: {"messages": [...]}
    elif isinstance(data, dict) and "messages" in data:
        contents = data["messages"]
    # Layout 2b: top-level list
    elif isinstance(data, list):
        contents = data

    if not isinstance(contents, list) or len(contents) < 2:
        return None

    messages = []
    has_model_role = False
    for item in contents:
        if not isinstance(item, dict):
            continue
        role = item.get("role", "")

        # Extract text — try "parts" first (Gemini API), then "content" (flat).
        text = ""
        parts = item.get("parts")
        if isinstance(parts, list):
            text_parts = []
            for p in parts:
                if isinstance(p, str):
                    text_parts.append(p)
                elif isinstance(p, dict) and "text" in p:
                    text_parts.append(p["text"])
            text = " ".join(text_parts).strip()
        else:
            text = _extract_content(item.get("content", ""))

        if not text:
            continue

        if role == "user":
            messages.append(("user", text))
        elif role == "model":
            messages.append(("assistant", text))
            has_model_role = True
        elif role == "assistant":
            # Defensive: some hand-crafted exports use "assistant" even
            # for Gemini sessions. Accept but don't flip has_model_role.
            messages.append(("assistant", text))

    # Disambiguator: must have seen at least one role="model" entry.
    # This prevents the Gemini parser from claiming Claude/ChatGPT data.
    if not has_model_role:
        return None

    if len(messages) >= 2:
        return _messages_to_transcript(messages)
    return None


def _try_claude_ai_json(data) -> Optional[str]:
    """Claude.ai JSON export: flat messages list or privacy export with chat_messages."""
    split = _try_claude_ai_json_split(data)
    if split is None:
        return None
    return "\n\n".join(split)


def _try_claude_ai_json_split(data) -> Optional[list]:
    """Same as ``_try_claude_ai_json`` but keeps each conversation in a
    privacy export as its own list entry instead of joining them.
    """
    if isinstance(data, dict):
        data = data.get("messages", data.get("chat_messages", []))
    if not isinstance(data, list):
        return None

    # Privacy export: array of conversation objects, each containing its own
    # message list under "chat_messages" or "messages" (both variants seen in the wild).
    if data and isinstance(data[0], dict) and ("chat_messages" in data[0] or "messages" in data[0]):
        transcripts = []
        for convo in data:
            if not isinstance(convo, dict):
                continue
            chat_msgs = convo.get("chat_messages") or convo.get("messages", [])
            messages = _collect_claude_messages(chat_msgs)
            if len(messages) >= 2:
                transcripts.append(_messages_to_transcript(messages))
        if transcripts:
            return transcripts
        return None

    # Flat messages list
    messages = _collect_claude_messages(data)
    if len(messages) >= 2:
        return [_messages_to_transcript(messages)]
    return None


def _collect_claude_messages(items) -> list:
    """Extract (role, text) pairs from a Claude.ai message list.

    Accepts both ``role`` (API format) and ``sender`` (privacy export) as the
    author field, and falls back to a top-level ``text`` key when the
    ``content`` blocks are empty or absent.
    """
    messages = []
    for item in items:
        if not isinstance(item, dict):
            continue
        role = item.get("role") or item.get("sender", "")
        text = _extract_content(item.get("content", "")) or (item.get("text") or "").strip()
        if role in ("user", "human") and text:
            messages.append(("user", text))
        elif role in ("assistant", "ai") and text:
            messages.append(("assistant", text))
    return messages


def _try_chatgpt_json(data) -> Optional[str]:
    """ChatGPT conversations.json with mapping tree.

    Every nested shape is type-checked rather than assumed: this parser is
    reached from ``_try_chatgpt_export_json_split`` for each element of any
    top-level JSON array, so it must return None on unrelated payloads that
    merely carry a ``mapping`` key instead of raising.
    """
    if not isinstance(data, dict) or not isinstance(data.get("mapping"), dict):
        return None
    mapping = data["mapping"]
    messages = []
    # Find root: prefer node with parent=None AND no message (synthetic root)
    root_id = None
    fallback_root = None
    for node_id, node in mapping.items():
        if not isinstance(node, dict):
            continue
        if node.get("parent") is None:
            if node.get("message") is None:
                root_id = node_id
                break
            elif fallback_root is None:
                fallback_root = node_id
    if not root_id:
        root_id = fallback_root
    if root_id:
        current_id = root_id
        visited = set()
        while current_id and current_id not in visited:
            visited.add(current_id)
            node = mapping.get(current_id)
            if not isinstance(node, dict):
                break
            msg = node.get("message")
            if isinstance(msg, dict):
                author = msg.get("author")
                role = author.get("role", "") if isinstance(author, dict) else ""
                content = msg.get("content", {})
                parts = content.get("parts") if isinstance(content, dict) else None
                if not isinstance(parts, list):
                    parts = []
                text = " ".join(str(p) for p in parts if isinstance(p, str) and p).strip()
                if role == "user" and text:
                    messages.append(("user", text))
                elif role == "assistant" and text:
                    messages.append(("assistant", text))
            children = node.get("children")
            next_id = children[0] if isinstance(children, list) and children else None
            # Node ids index a dict and a visited set, so anything unhashable
            # (a nested child object rather than an id) ends the walk.
            current_id = next_id if isinstance(next_id, str) else None
    if len(messages) >= 2:
        return _messages_to_transcript(messages)
    return None


def _try_chatgpt_export_json_split(data) -> Optional[list]:
    """ChatGPT data export: top-level array of conversation objects.

    The ``conversations.json`` OpenAI ships is an *array*, while
    ``_try_chatgpt_json`` handles the single conversation object inside it.
    Without this the whole export falls through to the plain-text path and is
    chunked as raw JSON: the drawers hold serialized structure sliced at
    arbitrary offsets, and every speaker turn is gone.

    Each conversation is kept as its own segment rather than concatenated, so
    per-conversation dedup survives a re-export (see ``normalize_conversations``);
    the joined form is reached through ``_try_normalize_json``.

    Runs after ``_try_gemini_json`` and ``_try_claude_ai_json_split`` and before
    the ``_try_chatgpt_json``/``_try_continue_json``/``_try_slack_json`` loop.
    That position is safe in both directions: Gemini requires a ``role="model"``
    entry and Claude.ai requires ``chat_messages``/``messages`` on the first
    element, neither of which a ChatGPT conversation object has, while Slack
    entries carry no ``mapping`` and Continue.dev sessions are not arrays at
    all, so this parser declines them and they fall through unchanged.
    """
    if not isinstance(data, list):
        return None

    transcripts = []
    for convo in data:
        transcript = _try_chatgpt_json(convo)
        if transcript:
            transcripts.append(transcript)
    # None, not [], so an array of other JSON still reaches the later parsers.
    return transcripts or None


def _try_slack_json(data) -> Optional[str]:
    """
    Slack channel export: [{"type": "message", "user": "...", "text": "..."}]

    Slack exports are multi-party chats where no speaker is inherently the
    "user" or "assistant".  To preserve exchange-pair chunking (which relies
    on ``>`` markers from the ``user`` role), we still alternate roles, but
    prefix each message with the speaker ID so downstream consumers can
    distinguish the original author.  A provenance header marks the
    transcript as a Slack import.
    """
    if not isinstance(data, list):
        return None
    messages = []
    seen_users = {}
    last_role = None
    for item in data:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        raw_user_id = item.get("user", item.get("username", ""))
        # Sanitize speaker ID: strip brackets, newlines, and control chars
        # to prevent chunk-boundary injection via crafted exports
        user_id = re.sub(r"[\[\]\n\r\x00-\x1f]", "_", raw_user_id).strip()
        text = item.get("text", "").strip()
        if not text or not user_id:
            continue
        if user_id not in seen_users:
            # Alternate roles so exchange chunking works with any number of speakers
            if not seen_users:
                seen_users[user_id] = "user"
            elif last_role == "user":
                seen_users[user_id] = "assistant"
            else:
                seen_users[user_id] = "user"
        last_role = seen_users[user_id]
        # Prefix with speaker ID so the original author is preserved
        messages.append((seen_users[user_id], f"[{user_id}] {text}"))
    if len(messages) >= 2:
        return _messages_to_transcript(messages) + _SLACK_PROVENANCE_FOOTER
    return None


def _try_continue_json(data) -> Optional[str]:
    """Continue.dev session JSON (~/.continue/sessions/*.json).

    Sessions contain a ``history`` array of ``{role, content}`` message objects,
    plus optional metadata (``title``, ``sessionId``, ``dateCreated``).
    System messages are skipped.  Tool-call messages (role ``tool``) are
    formatted inline when they contain text content.
    """
    if not isinstance(data, dict) or "history" not in data:
        return None
    history = data["history"]
    if not isinstance(history, list):
        return None

    messages = []
    for item in history:
        if not isinstance(item, dict):
            continue
        role = item.get("role", "")
        content = item.get("content", "")

        # Extract text from string or list-of-blocks content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("type") == "text":
                        parts.append(block.get("text", ""))
                elif isinstance(block, str):
                    parts.append(block)
            text = "\n".join(p for p in parts if p).strip()
        elif isinstance(content, str):
            text = content.strip()
        else:
            continue

        if not text:
            continue

        if role == "user":
            messages.append(("user", text))
        elif role == "assistant":
            messages.append(("assistant", text))
        elif role == "tool":
            # Append tool output to the previous assistant turn if possible
            if messages and messages[-1][0] == "assistant":
                prev_role, prev_text = messages[-1]
                messages[-1] = (prev_role, prev_text + "\n" + f"[tool] {text}")
        # Skip system and other roles

    if len(messages) >= 2:
        return _messages_to_transcript(messages)
    return None


def _extract_content(content, tool_use_map: dict = None, verbatim: bool = False) -> str:
    """Pull text from content — handles str, list of blocks, or dict.

    Args:
        content: Message content — string, list of content blocks, or dict.
        tool_use_map: Optional mapping of tool_use_id → tool_name, used to
                      select the right formatting strategy for tool_result blocks.
        verbatim: When True, tool_use blocks aren't truncated and tool_result
                  blocks aren't head/tail/byte-capped or omitted.
    """
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                block_type = item.get("type")
                if block_type == "text":
                    parts.append(item.get("text", ""))
                elif block_type == "tool_use":
                    parts.append(_format_tool_use(item, verbatim=verbatim))
                elif block_type == "tool_result":
                    tid = item.get("tool_use_id", "")
                    tname = (tool_use_map or {}).get(tid, "Unknown")
                    result_content = item.get("content", "")
                    formatted = _format_tool_result(result_content, tname, verbatim=verbatim)
                    if formatted:
                        parts.append(formatted)
        return "\n".join(p for p in parts if p).strip()
    if isinstance(content, dict):
        return content.get("text", "").strip()
    return ""


def _format_tool_use(block: dict, verbatim: bool = False) -> str:
    """Format a tool_use block into a human-readable one-liner.

    When ``verbatim=True``, the Bash command and unknown-tool JSON input
    are not truncated.
    """
    name = block.get("name", "Unknown")
    inp = block.get("input", {})
    if isinstance(inp, list):
        inp = {}

    if name == "Bash":
        cmd = inp.get("command", "")
        if not verbatim and len(cmd) > 200:
            cmd = cmd[:200] + "..."
        return f"[Bash] {cmd}"

    if name == "Read":
        path = inp.get("file_path", "?")
        offset = inp.get("offset")
        limit = inp.get("limit")
        if offset is not None and limit is not None:
            try:
                return f"[Read {path}:{offset}-{int(offset) + int(limit)}]"
            except (ValueError, TypeError):
                return f"[Read {path}:{offset}+{limit}]"
        return f"[Read {path}]"

    if name == "Grep":
        pattern = inp.get("pattern", "")
        target = inp.get("path") or inp.get("glob") or ""
        return f"[Grep] {pattern} in {target}"

    if name == "Glob":
        pattern = inp.get("pattern", "")
        return f"[Glob] {pattern}"

    if name in ("Edit", "Write"):
        path = inp.get("file_path", "?")
        return f"[{name} {path}]"

    # Unknown tool — serialize input, truncate
    summary = json.dumps(inp, separators=(",", ":"))
    if not verbatim and len(summary) > 200:
        summary = summary[:200] + "..."
    return f"[{name}] {summary}"


_TOOL_RESULT_MAX_LINES_BASH = 20  # head and tail line count
_TOOL_RESULT_MAX_MATCHES = 20  # Grep/Glob cap
_TOOL_RESULT_MAX_BYTES = 2048  # fallback cap for unknown tools

# Tool output that isn't text: a binary piped to stdout, or a bundled JS line.
# Measured in wing plan_realm_watch on 2026-10-20: 18 drawers of UTF-16 / U+FFFD
# fragments and minified-JS chunks surfaced as "essential story" recall. They
# are not anyone's words, so they are replaced by a marker that keeps the size.
_BINARY_MIN_CHARS = 64
_BINARY_MAX_PRINTABLE = 0.85  # below this share of printable chars: binary
_MINIFIED_MIN_LINE = 1000
_MINIFIED_MAX_SPACE = 0.05
_MINIFIED_MIN_CODE_PUNCT = 0.10  # ; { } ( ) = per char; JSON and prose are far lower
_CODE_PUNCT = frozenset(";{}()=")


def _looks_binary(text: str) -> bool:
    if len(text) < _BINARY_MIN_CHARS:
        return False
    printable = sum(1 for c in text if (c.isprintable() and c != "�") or c in "\n\t")
    return printable / len(text) < _BINARY_MAX_PRINTABLE


def _looks_minified(line: str) -> bool:
    n = len(line)
    if n < _MINIFIED_MIN_LINE:
        return False
    spaces = sum(1 for c in line if c.isspace())
    punct = sum(1 for c in line if c in _CODE_PUNCT)
    return spaces / n < _MINIFIED_MAX_SPACE and punct / n >= _MINIFIED_MIN_CODE_PUNCT


def _omit_non_text(text: str) -> str:
    """Replace binary output, or minified-code lines, with a size marker."""
    if _looks_binary(text):
        return f"[binary output omitted: {len(text)} chars]"
    if len(text) < _MINIFIED_MIN_LINE:
        return text
    lines = text.split("\n")
    if not any(_looks_minified(line) for line in lines):
        return text
    return "\n".join(
        f"[minified code line omitted: {len(line)} chars]" if _looks_minified(line) else line
        for line in lines
    )


def _format_tool_result(content, tool_name: str, verbatim: bool = False) -> str:
    """Format a tool_result based on the originating tool's type.

    Args:
        content: Result text (str) or list of content blocks (list of dicts).
        tool_name: Name of the tool that produced this result.
        verbatim: When True, full output is included — Read/Edit/Write
                  results are no longer omitted, Bash output isn't head/tail
                  collapsed, Grep/Glob match lists aren't capped, and
                  unknown-tool output isn't byte-capped.

    Returns:
        Formatted string prefixed with ``→ ``, or empty string if omitted.
    """
    # Normalize list-of-blocks to plain text
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif isinstance(item, str):
                parts.append(item)
        text = "\n".join(parts)
    else:
        text = str(content) if content else ""

    text = text.strip()
    if not text:
        return ""
    # In every mode, verbatim included: this isn't anyone's words.
    text = _omit_non_text(text)

    # Read/Edit/Write — omit result (content is in palace or git).
    # In verbatim mode, include the full result so the transcript carries
    # exactly what Claude saw.
    if tool_name in ("Read", "Edit", "Write"):
        if not verbatim:
            return ""
        return "→ " + "\n→ ".join(text.split("\n"))

    lines = text.split("\n")

    # Bash — head + tail (full output in verbatim mode).
    if tool_name == "Bash":
        if verbatim:
            return "→ " + "\n→ ".join(lines)
        n = _TOOL_RESULT_MAX_LINES_BASH
        if len(lines) <= n * 2:
            return "→ " + "\n→ ".join(lines)
        head = lines[:n]
        tail = lines[-n:]
        omitted = len(lines) - 2 * n
        return (
            "→ "
            + "\n→ ".join(head)
            + f"\n→ ... [{omitted} lines omitted] ..."
            + "\n→ "
            + "\n→ ".join(tail)
        )

    # Grep/Glob — cap matches (full list in verbatim mode).
    if tool_name in ("Grep", "Glob"):
        if verbatim:
            return "→ " + "\n→ ".join(lines)
        cap = _TOOL_RESULT_MAX_MATCHES
        if len(lines) <= cap:
            return "→ " + "\n→ ".join(lines)
        kept = lines[:cap]
        remaining = len(lines) - cap
        return "→ " + "\n→ ".join(kept) + f"\n→ ... [{remaining} more matches]"

    # Unknown — byte cap (uncapped in verbatim mode).
    if not verbatim and len(text) > _TOOL_RESULT_MAX_BYTES:
        return "→ " + text[:_TOOL_RESULT_MAX_BYTES] + f"... [truncated, {len(text)} chars]"
    return "→ " + text


def _transcript_pieces(messages: list, last: bool = True, harness=()) -> list:
    """The transcript of ``messages`` as pieces, in order: ``("u", text)`` is a
    user turn, rendered as ``"> " + spellchecked text + "\\n"``, ``("h", text)``
    is one the harness wrote (its index is in ``harness``), rendered the same
    but not collected as the user's words, and ``("l", text)`` is literal text. Rendered and joined they give
    :func:`_messages_to_transcript` exactly; with ``last=False`` the text keeps
    the newline that function drops at the very end, so the pieces of a
    prefix of whole blocks can be followed by the pieces of the rest.

    A block is a user turn with the assistant turn after it, or one message
    alone (:func:`_messages_to_transcript`'s pairing). User text stays raw: the
    speller in force at render time decides it, as in a full read.
    """
    pieces = []
    i, n = 0, len(messages)
    while i < n:
        role, text = messages[i]
        if role == "user":
            pieces.append(("h" if i in harness else "u", text))
            if i + 1 < n and messages[i + 1][0] == "assistant":
                pieces.append(("l", messages[i + 1][1]))
                pieces.append(("l", "\n\n"))
                i += 2
            else:
                pieces.append(("l", "\n"))
                i += 1
        else:
            pieces.append(("l", text))
            pieces.append(("l", "\n\n"))
            i += 1
    if last and pieces:
        pieces[-1] = ("l", pieces[-1][1][:-1])
    return pieces


def _final_block_start(messages: list) -> int:
    """Where the last block of ``messages`` starts (``len`` when empty). The
    blocks before it are final: the fold only ever changes the last message,
    and a role never changes, so their pairing cannot change either."""
    i, n, start = 0, len(messages), len(messages)
    while i < n:
        start = i
        if messages[i][0] == "user" and i + 1 < n and messages[i + 1][0] == "assistant":
            i += 2
        else:
            i += 1
    return start


def _user_text_fixer(spellcheck: bool = True):
    """The read-time fix for user text: the speller, or None (off, or not installed)."""
    if not spellcheck:
        return None
    try:
        from mempalace.spellcheck import spellcheck_user_text

        return spellcheck_user_text
    except ImportError:
        return None


def _render_piece(kind: str, text: str, fix) -> str:
    if kind == "l":
        return text
    text = fix(text) if fix is not None else text
    # The incremental Claude Code read renders here, not through _messages_to_transcript: a caller collecting the
    # user's messages (#584) must see them on this path too.
    sink = USER_MESSAGE_SINK.get()
    if sink is not None and kind == "u":
        sink.append(text)
    return "> " + text + "\n"


def _render_pieces(pieces, spellcheck: bool = True) -> str:
    """Join pieces (:func:`_transcript_pieces`) into transcript text."""
    _mark_roles_seen()
    fix = _user_text_fixer(spellcheck)
    return "".join(_render_piece(kind, text, fix) for kind, text in pieces)


def _render_pieces_draining(pieces: list, spellcheck: bool = True) -> str:
    """:func:`_render_pieces`, emptying ``pieces`` as it goes: each piece is
    dropped once it is rendered, so for user text (stored raw, rendered here)
    the read holds the rendered pieces and then the joined transcript, never
    the stored text as well. The caller must hold no other reference to the
    pieces' text for that to free anything."""
    _mark_roles_seen()
    fix = _user_text_fixer(spellcheck)
    pieces.reverse()
    out = []
    while pieces:
        kind, text = pieces.pop()
        out.append(_render_piece(kind, text, fix))
    text = None
    return "".join(out)


# Where the user's turns go while a caller collects them (#584). The
# transcript marks only the FIRST line of a user message with ``> ``, so once
# it is rendered the later lines of that message are indistinguishable from
# the assistant's reply. A caller that needs the user's words with their role
# still attached (the rule-candidate flagger) opens
# :func:`collect_user_messages`; the sink stays ``None`` otherwise, so the
# normal path neither pays for nor keeps a second copy.
USER_MESSAGE_SINK: "contextvars.ContextVar[Optional[list]]" = contextvars.ContextVar(
    "mempalace_user_message_sink", default=None
)


class _UserMessages(list):
    """The collected user texts, plus ``had_roles``: whether any transcript
    with role records was rendered inside the block. An empty list with
    ``had_roles`` set means the conversation had no user turn (a model-only
    Gemini export), not that roles were unknown; the flagger must not fall
    back to ``>`` lines then (CodeRabbit on mp#658)."""

    had_roles = False


def _mark_roles_seen() -> None:
    sink = USER_MESSAGE_SINK.get()
    if sink is not None:
        sink.had_roles = True


@contextmanager
def collect_user_messages():
    """Collect every user message text that :func:`_messages_to_transcript`
    renders inside the block, after spellcheck, exactly as it stands in the
    transcript minus the leading ``> `` marker. A user turn the harness wrote
    (a compaction summary, a skill's or command's body) is rendered but not
    collected.

    A format with no role record (a plain ``>``-quoted text file) leaves the
    list empty with ``had_roles`` False.
    """
    messages = _UserMessages()
    token = USER_MESSAGE_SINK.set(messages)
    try:
        yield messages
    finally:
        USER_MESSAGE_SINK.reset(token)


def _messages_to_transcript(messages: list, spellcheck: bool = True, harness=()) -> str:
    """Convert [(role, text), ...] to transcript format with > markers.

    ``harness`` holds the indexes of the user turns the harness wrote: they are
    rendered like any other, but not collected as the user's words.
    """
    if spellcheck:
        try:
            from mempalace.spellcheck import spellcheck_user_text

            _fix = spellcheck_user_text
        except ImportError:
            _fix = None
    else:
        _fix = None

    sink = USER_MESSAGE_SINK.get()
    _mark_roles_seen()
    lines = []
    i = 0
    while i < len(messages):
        role, text = messages[i]
        if role == "user":
            if _fix is not None:
                text = _fix(text)
            if sink is not None and i not in harness:
                sink.append(text)
            lines.append(f"> {text}")
            if i + 1 < len(messages) and messages[i + 1][0] == "assistant":
                lines.append(messages[i + 1][1])
                i += 2
            else:
                i += 1
        else:
            lines.append(text)
            i += 1
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python normalize.py <filepath>")
        sys.exit(1)
    filepath = sys.argv[1]
    result = normalize(filepath)
    quote_count = sum(1 for line in result.split("\n") if line.strip().startswith(">"))
    print(f"\nFile: {os.path.basename(filepath)}")
    print(f"Normalized: {len(result)} chars | {quote_count} user turns detected")
    print("\n--- Preview (first 20 lines) ---")
    print("\n".join(result.split("\n")[:20]))
