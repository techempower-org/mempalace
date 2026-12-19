"""Split a drawer's text for storage without cutting a secret in two (#667).

The backend redacts each stored document on its own (#596). A text above ``chunk_size``
split at fixed offsets reaches it as pieces, so a secret across a cut is judged as two
fragments, and each can be too short for its rule. Here the whole text is redacted once
first, and only then split: a secret is already its placeholder when the cut is chosen.

The cut itself lands on whitespace near ``chunk_size`` when there is any in the last
quarter of the chunk, and never inside a placeholder, so a reader of one chunk sees whole
words and whole placeholders. A run with no whitespace in that window (a long hash, a
wall of one character) is still cut at ``chunk_size``: its secrets, if any, were replaced
before the cut.
"""

from __future__ import annotations

from .redact import _PLACEHOLDER_RX, redact

# How far back from ``chunk_size`` a cut may move to reach whitespace, as a share of the chunk.
_LOOKBACK = 4


def _cut(text: str, start: int, end: int, holds: list) -> int:
    """The end of the chunk that starts at ``start``, at most ``end``, past ``start``."""
    floor = start + max(1, (end - start) - (end - start) // _LOOKBACK)
    if not (text[end - 1].isspace() or text[end].isspace()):
        space = max(text.rfind(c, floor, end) for c in (" ", "\n", "\t", "\r"))
        if space >= floor:
            end = space + 1
    for a, b in holds:
        if a < end < b:
            # A placeholder is never cut: the chunk ends before one it reaches into, and runs to
            # the end of one it starts with, however long (xreview r1: a chunk under a placeholder).
            end = a if a > start else b
            break
    return end


def storage_chunks(text: str, chunk_size: int) -> list:
    """``text`` redacted as a whole, then split into documents of at most ``chunk_size`` characters.

    A chunk that starts with a placeholder runs to that placeholder's end, so it may be longer
    than ``chunk_size`` when the placeholder is; a placeholder is never cut.
    """
    chunk_size = max(1, int(chunk_size or 1))
    if text == "":
        return [""]
    clean = redact(text)
    holds = [(m.start(), m.end()) for m in _PLACEHOLDER_RX.finditer(clean)]
    out, start, n = [], 0, len(clean)
    while start < n:
        end = min(start + chunk_size, n)
        if end < n:
            end = _cut(clean, start, end, holds)
        out.append(clean[start:end])
        start = end
    return out


def legacy_chunk_count(text: str, chunk_size: int) -> int:
    """How many chunks the fixed-offset split before #667 made of ``text`` (for idempotency probes)."""
    chunk_size = max(1, int(chunk_size or 1))
    return max(1, -(-len(text) // chunk_size))
