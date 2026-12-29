"""Verbatim always (CLAUDE.md): every drawer a miner files is the source's own words.

The property, for the project miner and the conversation miner: each drawer's text, with every redaction placeholder
read as "some non-empty text was here", is one contiguous span of the normalized source. "Normalized" is named per
miner and is the only change allowed:

- project files: the text as the miner reads it, stripped at both ends, NUL characters removed (the backends refuse
  NUL; mempalace.convo_miner._chunk_matches_stored names the same rule);
- conversations: ``mempalace.normalize.normalize(path)`` (the transcript rendered as ``> user`` / reply text), NUL
  characters removed, and on both sides every paragraph break (a run of line breaks with at least one blank line,
  with the spaces and tabs around it) read as one blank line (``_paragraph_breaks``). That last one is a stated
  bound, not the promise: the paragraph chunker (convo_miner._chunk_by_paragraph) splits on blank lines, strips each
  paragraph and rejoins with one blank line, so a longer run of blank lines, or indentation at a paragraph's start,
  is not stored as written. ``test_paragraph_breaks_are_kept_exactly`` pins the exact form as a strict xfail, so it
  turns red (XPASS) the day the chunker keeps them and the bound can go.

This is a membership check: a drawer that summarizes, reorders, joins non-adjacent text or adds words of its own fails
unless the result happens to equal another span of the source; it does not prove a drawer came from the place the
chunker chose. Coverage (the union of the drawers' possible places covers every character but line breaks) is checked
on the two fixed sources only. The generated mining properties check every drawer that is filed, and allow a mine
that files none; they check no coverage. Sources are generated at run time (hypothesis), including a fake AWS-shaped
key so a placeholder is exercised; nothing real is read.
"""

from __future__ import annotations

import json
import random
import re
import string
from pathlib import Path

import chromadb
import pytest
import yaml
from hypothesis import HealthCheck, example, given, seed, settings
from hypothesis import strategies as st

from mempalace.convo_miner import mine_convos
from mempalace.miner import chunk_text, mine
from mempalace.normalize import normalize
from mempalace.redact import _PLACEHOLDER_RX, redact

_KEY = "AKIA" + "".join(
    random.Random(11).choice(string.ascii_uppercase + string.digits) for _ in range(16)
)

# words with punctuation, unicode, tabs and the odd fake key; lines and paragraphs of varying length
_word = st.one_of(
    st.text(
        alphabet=string.ascii_letters + string.digits + "_-.,;:!?()'\"/", min_size=1, max_size=12
    ),
    st.sampled_from(["naïve", "café", "日本語", "emoji🙂", "tab\there", "x" * 40, _KEY]),
)
_line = st.lists(_word, min_size=0, max_size=25).map(" ".join)
_para = st.lists(_line, min_size=1, max_size=12).map("\n".join)
_doc = st.lists(_para, min_size=1, max_size=12).map("\n\n".join)


# the in-context reading (_context_spans): the most characters a placeholder inside a drawer is read to stand for
# (a find, cheap), and the most a drawer's first or last placeholder is (one redaction per position tried). A fake
# key is 20 characters, and a run of digit groups the PIN rule takes as one value is shorter in generated text
_VALUE_REACH = 400
_EDGE_REACH = 64


def _pattern(drawer: str) -> tuple[re.Pattern, list[str]]:
    """The drawer as a pattern (literal text, each placeholder one captured whitespace-free token) and its
    placeholders in order."""
    parts, placeholders, pos = [], [], 0
    for m in _PLACEHOLDER_RX.finditer(drawer):
        parts.append(re.escape(drawer[pos : m.start()]))
        parts.append(r"(\S+)")
        placeholders.append(m.group(0))
        pos = m.end()
    parts.append(re.escape(drawer[pos:]))
    return re.compile("(?=(" + "".join(parts) + "))"), placeholders


def _stands_for(span: str, placeholder: str) -> bool:
    """The redactor replaces this whole span, on its own, with exactly this placeholder: a wildcard must not absorb
    unredacted text beside the value (CodeRabbit on #775), nor stand for another kind (review round 1)."""
    return redact(span) == placeholder


def _verbatim(drawer: str, source: str) -> bool:
    """One contiguous span of the source, each placeholder standing for a value the redactor replaces with it.

    This is membership: the drawer occurs somewhere in the source. It does not prove the drawer came from the place
    the chunker chose; a corrupted drawer equal to another span of the source passes (repeated text makes that
    easy). A placeholder is read as one whitespace-free token, accepted when the redactor replaces it wholly and on its
    own, or when it turns the whole span into exactly this drawer: that is what the write boundary does to a drawer
    (redact_documents, one document at a time), and it covers a value redacted only in context (digits beside a PIN
    word, #809). When that finds no place, a value may hold a space or a line break ("12 34" taken as one value; see
    _context_spans). Bounds: see _spans and _context_spans."""
    return bool(_spans(drawer, source))


def _spans(drawer: str, source: str, every: bool = False) -> list[tuple[int, int]]:
    """The places this matcher accepts the drawer in the source, as (start, end): each placeholder one
    whitespace-free token, accepted when the redactor replaces every token on its own with its placeholder, or turns
    the whole span into exactly the drawer. At each position only the first token allocation the regex finds is
    tried. When that finds no place, the in-context places (_context_spans). With ``every`` (the coverage reading,
    _uncovered), the in-context places are added beside the token places, each with every start and end that fits:
    a drawer with a token place can also have a place only the in-context reading sees (CodeRabbit 5087326114)."""
    places = []
    pattern, placeholders = _pattern(drawer)
    for m in pattern.finditer(source):
        whole, spans = m.group(1), m.groups()[1:]
        if (
            all(_stands_for(span, ph) for span, ph in zip(spans, placeholders))
            or redact(whole) == drawer
        ):
            places.append((m.start(), m.start() + len(whole)))
    if placeholders and every:
        places = sorted(set(places) | set(_context_spans(drawer, source, every=True)))
    elif placeholders and not places:
        places = _context_spans(drawer, source)
    return places


def _context_spans(drawer: str, source: str, every: bool = False) -> list[tuple[int, int]]:
    """The source spans the redactor turns into exactly this drawer, found without backtracking, for a value the token
    reading cannot see: several tokens taken as one value in context ("12 34 (PIN" redacts to
    "[redacted code] (PIN", Flow f610e579).

    The drawer's text between placeholders is found in order, each piece at its first occurrence within
    _VALUE_REACH characters of the last, and the span it marks is accepted only when redact(span) == drawer. A drawer
    that starts (ends) with a placeholder may start (end) anywhere but on whitespace within _EDGE_REACH characters of
    its first (last) text, nearest first: a chunk starts mid-word after its overlap. Each candidate costs one
    redaction. Bounds: adjacent placeholders, a drawer that is only placeholders, a value holding the text that
    follows it, or an edge value longer than _EDGE_REACH are not found. Membership needs one place, so by default
    the first start that fits ends the search, with its nearest end: the shortest edge value that fits. ``every``
    keeps every start and every end that fits (up to _EDGE_REACH squared redactions per occurrence), so the coverage
    union covers the longest edge value too (CodeRabbit 5087326114)."""
    pieces, pos = [], 0
    for m in _PLACEHOLDER_RX.finditer(drawer):
        pieces.append(drawer[pos : m.start()])
        pos = m.end()
    pieces.append(drawer[pos:])
    head, middle, tail = pieces[0], pieces[1:-1], pieces[-1]
    texts = [p for p in pieces if p]
    if any(not p for p in middle) or not texts:
        return []
    out = set()
    first = texts[0]
    q = source.find(first)
    while q >= 0:
        at, rest = q + len(first), list(middle[1:] if not head and middle else middle)
        if head:
            starts = [q]
        else:
            lo = max(0, q - _EDGE_REACH)
            starts = [s for s in range(q - 1, lo - 1, -1) if not source[s].isspace()]
        if not head and not middle:  # the drawer is one placeholder and its tail, already placed
            rest, tail_at = [], at
        else:
            tail_at = None
        for piece in rest:
            found = source.find(piece, at + 1, at + _VALUE_REACH + len(piece))
            if found < 0:
                break
            at = found + len(piece)
        else:
            if tail_at is not None:
                ends = [tail_at]
            elif tail:
                found = source.find(tail, at + 1, at + _VALUE_REACH + len(tail))
                ends = [found + len(tail)] if found >= 0 else []
            else:
                hi = min(len(source), at + _EDGE_REACH)
                ends = [e for e in range(at + 1, hi + 1) if not source[e - 1].isspace()]
            for s in starts:
                fits = (e for e in ends if redact(source[s:e]) == drawer)
                if every:
                    out.update((s, e) for e in fits)
                    continue
                e = next(fits, None)
                if e is not None:
                    out.add((s, e))
                    break
        q = source.find(first, q + 1)
    return sorted(out)


def _uncovered(drawers: list[str], source: str) -> str:
    """The source characters that no possible place of any drawer covers, every line break excepted.

    A union over possible places, not occurrence-preserving: one stored copy of repeated text covers every
    occurrence, and any line break counts as a legitimate boundary. Over the places _spans accepts, the union errs
    toward covered; a place _spans misses (its bound) can show as a loss. Every drawer with a placeholder adds its
    in-context places, each start and end that fits (``every``). It catches what "is a span" cannot: text lost at a
    drawer's edge (a truncated drawer is still a span).
    The fixed sources are made of unique lines so each drawer has one place there."""
    seen = bytearray(len(source))
    for d in drawers:
        for a, b in _spans(d, source, every=True):
            seen[a:b] = b"\x01" * (b - a)
    return "".join(ch for i, ch in enumerate(source) if not seen[i] and ch != "\n")


_BREAK = re.compile(r"[ \t]*\n(?:[ \t]*\n)+[ \t]*")


def _paragraph_breaks(text: str) -> str:
    """Every paragraph break (line breaks with a blank line among them, and the spaces and tabs around them) as one
    blank line: the conversation miner's stated bound, see the module docstring."""
    return _BREAK.sub("\n\n", text)


def _drawers(palace: Path) -> list[tuple[str, dict]]:
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    got = col.get(include=["documents", "metadatas"])
    return list(zip(got["documents"], got["metadatas"]))


def test_the_instrument_sees_a_change():
    """Positive and negative controls for the matcher itself."""
    src = f"alpha beta {_KEY} gamma\ndelta"
    assert _verbatim("beta", src)
    assert _verbatim(redact(f"beta {_KEY} gamma"), src), (
        "a placeholder stands for the value it replaced"
    )
    assert redact(f"beta {_KEY} gamma") != f"beta {_KEY} gamma", (
        "precondition: the fake key is redacted"
    )
    assert not _verbatim("beta gamma", src), "a dropped word is caught"
    assert not _verbatim("alpha  beta", src), "a changed space is caught"
    assert not _verbatim("delta\nalpha", src), "a reordering is caught"
    assert not _verbatim("Alpha beta", src), "a changed letter is caught"
    # CodeRabbit on #775: a placeholder must not absorb an unredacted word beside the value it replaced
    placeholder = redact(_KEY)
    assert placeholder != _KEY and _PLACEHOLDER_RX.fullmatch(placeholder)
    src2 = f"alpha {_KEY} beta gamma"
    assert _verbatim(f"alpha {placeholder} beta gamma", src2), "the placeholder stands for the key"
    assert not _verbatim(f"alpha {placeholder} gamma", src2), (
        "a word dropped beside a placeholder is caught"
    )
    assert not _verbatim(f"{placeholder} gamma", f"{_KEY} beta gamma"), "the same at the start"
    # review round 1 on #775: a placeholder stands only for a span the redactor replaces wholly with that placeholder
    assert not _stands_for(_KEY + "!", "[redacted code]"), (
        "another kind, with text left over, is no match"
    )
    assert not _stands_for(_KEY + "!", placeholder), (
        "a span with unredacted text left over is no match"
    )
    assert _stands_for(_KEY, placeholder)
    assert not _stands_for(_KEY, "[redacted code]"), "another kind alone is no match"
    # Flow f610e579: a value the redactor replaces only in context (digits beside a PIN word, #809), and one
    # whose placeholder stands for digit groups with a space between them; the drawer is what the write
    # boundary makes of that span, so it is verbatim
    for span in ("ab 57 (PIN cd", "ab 12 34 (PIN cd", "Pin 9 x", "PIN\n\n42 x", "Pin 12\n34 x"):
        assert redact(span) != span, f"precondition: {span!r} is redacted"
        assert _verbatim(redact(span), f"zz {span} zz"), f"in context: {span!r}"
    assert not _verbatim(redact("ab 57 (PIN"), "ab 57 x (PIN"), "a word dropped beside it is caught"
    assert not _verbatim("ab [redacted code] cd", "ab 57 cd"), (
        "a placeholder where the redactor replaces nothing is caught"
    )
    # several tokens as one value, with a placeholder at the drawer's start or end (the token reading finds no place)
    for span in ("57 ab 12 34 (PIN cd", "Pin 12 34 x 56"):
        assert not list(_pattern(redact(span))[0].finditer(span)), f"precondition: {span!r}"
        assert _verbatim(redact(span), f"zz {span} zz"), f"in context: {span!r}"
    assert not _verbatim(redact("57 ab 12 34 (PIN cd"), "zz 57 ab 12 34 x (PIN cd zz")
    assert not _verbatim(redact("Pin 12 34 x 56"), "zz Pin 12 34 y 56 zz")
    assert not _verbatim(redact("PIN 57").removeprefix("PIN "), "57 x"), "a placeholder alone"
    # a drawer that starts, or ends, with a value redacted in context
    assert _verbatim(redact("57 (PIN cd"), "zz 57 (PIN cd zz")
    assert _verbatim(redact("cd Pin 9"), "zz cd Pin 9 zz")
    assert redact("57 (PIN cd").startswith("[") and redact("cd Pin 9").endswith("]"), "precondition"
    assert not _verbatim(redact("57 (PIN cd"), "zz 57 x (PIN cd zz"), (
        "a word dropped after it is caught"
    )
    assert _uncovered([redact("PIN 4821")], "PIN 4821") == "", (
        "the in-context place covers the whole value, not only its shortest reading"
    )
    # CodeRabbit 5087326114: a drawer with a token place can have another place only the in-context reading sees,
    # and that reading keeps every start (a leading value) and every end (a trailing value) that fits
    assert (
        _uncovered(["Pin [redacted code] x"], "zz Pin 9 x and Pin 12 34 x zz") == "zz  and  zz"
    ), "an in-context place beside a token place"
    assert _uncovered(["[redacted code] (PIN cd"], "zz 12 34 (PIN cd zz") == "zz  zz", "every start"
    assert redact("Pin 12 34") == "Pin [redacted code]", (
        "precondition: both digit groups are one value"
    )
    assert _uncovered(["Pin [redacted code]"], "zz Pin 12 34") == "zz ", "every end"


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_doc, st.sampled_from([(800, 100, 50), (200, 50, 10), (120, 0, 1)]))
def test_chunk_text_cuts_only(content, sizes):
    size, overlap, min_size = sizes
    source = content.strip()
    for c in chunk_text(
        content, "f.md", chunk_size=size, chunk_overlap=overlap, min_chunk_size=min_size
    ):
        assert c["content"] in source


def _project(root: Path, files: dict) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    (root / "mempalace.yaml").write_text(
        yaml.dump({"wing": "verbatim", "rooms": [{"name": "general", "description": "General"}]})
    )


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(st.lists(_doc, min_size=1, max_size=3))
# Flow f610e579: a draw put digits before a "PIN" word, which #809 redacts only in context, and the matcher read
# the placeholder alone ("[redacted code] (PIN" not in the source); the draw itself was in one run's example
# database, so these are its shape: one run of digits, and two groups the redactor takes as one value
@example(["the quick brown fox jumps over the lazy dog, again and again 57 (PIN here"])
@example(["the quick brown fox jumps over the lazy dog, again and again 12 34 (PIN cd"])
def test_project_mine_files_the_source_words(tmp_path_factory, docs):
    tmp = tmp_path_factory.mktemp("proj")
    files = {f"src/f{i}.md": d for i, d in enumerate(docs)}
    _project(tmp / "project", files)
    mine(str(tmp / "project"), str(tmp / "palace"))
    sources = {
        str((tmp / "project" / rel).resolve()): text.strip().replace("\x00", "")
        for rel, text in files.items()
    }
    palace = tmp / "palace"
    drawers = _drawers(palace) if palace.exists() and any(palace.iterdir()) else []
    for doc, meta in drawers:
        src = sources.get(str(Path(meta["source_file"]).resolve()))
        assert src is not None, "a drawer names a file the test did not write"
        assert _verbatim(doc, src), (
            f"drawer not verbatim from {Path(meta['source_file']).name}: {doc[:120]!r}"
        )


def _transcript(path: Path, turns: list[tuple[str, str]]) -> None:
    rows = []
    for i, (user, reply) in enumerate(turns):
        ts = f"2026-12-20T10:{i % 60:02d}:00Z"
        rows.append({"type": "user", "timestamp": ts, "message": {"role": "user", "content": user}})
        rows.append(
            {
                "type": "assistant",
                "timestamp": ts,
                "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]},
            }
        )
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )


# turns of a transcript: up to 8 (user paragraph, assistant document) pairs; a draw can run past hypothesis's
# entropy cap, so a few seeds in a hundred end in a data_too_large health check before the test body runs:
# that check is suppressed here, since large transcripts are the point of this strategy
_TURNS = st.lists(
    st.tuples(_para.filter(str.strip), _doc.filter(str.strip)), min_size=2, max_size=8
)
_CONVO_SETTINGS = settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.function_scoped_fixture,
        HealthCheck.data_too_large,
    ],
)


def test_a_transcript_draw_that_runs_large_is_not_a_failure():
    """Under hypothesis 6.179.0, seed 78 draws turns past the entropy cap often enough that the
    convo test failed with FailedHealthCheck (data_too_large), a red no mempalace code ran in
    (gpu0 12-25). The seed is pinned; a hypothesis that draws differently may not trip it."""

    @seed(78)
    @settings(_CONVO_SETTINGS, database=None)
    @given(_TURNS)
    def draw(turns):
        assert len(turns) >= 2

    draw()


@_CONVO_SETTINGS
@given(_TURNS)
def test_convo_mine_files_the_transcript_words(tmp_path_factory, turns):
    tmp = tmp_path_factory.mktemp("convo")
    convos = tmp / "convos"
    convos.mkdir()
    path = convos / "session.jsonl"
    _transcript(path, turns)
    source = _paragraph_breaks(normalize(str(path)).replace("\x00", ""))
    mine_convos(str(convos), str(tmp / "palace"), wing="verbatim")
    palace = tmp / "palace"
    if not (palace.exists() and any(palace.iterdir())):
        return
    for doc, _meta in _drawers(palace):
        assert _verbatim(_paragraph_breaks(doc), source), (
            f"drawer not verbatim from the transcript: {doc[:120]!r}"
        )


_FIXED = (
    "# Notes\n\nThe deploy used "
    + _KEY
    + " for the bucket, then café naïve 日本語.\n\n"
    + "\n".join(
        f"line {i}: the quick brown fox jumps over the lazy dog {i * 7}" for i in range(120)
    )
    + "\n\nclosing paragraph with\ttabs and  double  spaces.\n"
)


def test_a_fixed_project_is_filed_verbatim_and_seen(tmp_path):
    """Non-vacuous: a known source must produce several drawers, each verbatim."""
    _project(tmp_path / "project", {"docs/notes.md": _FIXED})
    mine(str(tmp_path / "project"), str(tmp_path / "palace"))
    drawers = _drawers(tmp_path / "palace")
    assert len(drawers) >= 5, "the fixture is long enough for several chunks"
    source = _FIXED.strip()
    assert any(_PLACEHOLDER_RX.search(d) for d, _m in drawers), (
        "positive control: the fake key was redacted"
    )
    assert not any(_KEY in d for d, _m in drawers), "the fake key is not stored"
    for doc, _meta in drawers:
        assert _verbatim(doc, source), doc[:120]
    lost = _uncovered([d for d, _m in drawers], source)
    assert not lost, f"source text in no drawer: {lost[:80]!r}"


def test_a_fixed_transcript_is_filed_verbatim_and_seen(tmp_path):
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "session.jsonl"
    turns = [
        (
            f"question {i}: what about the bucket {_KEY if i == 3 else ''} and café?",
            "\n\n".join(
                f"answer {i}.{j}: " + " ".join(f"w{i}x{j}x{k}" for k in range(30)) for j in range(4)
            ),
        )
        for i in range(12)
    ]
    _transcript(path, turns)
    source = normalize(str(path)).replace("\x00", "")
    mine_convos(str(convos), str(tmp_path / "palace"), wing="verbatim")
    drawers = _drawers(tmp_path / "palace")
    assert len(drawers) >= 5, "twelve exchanges make several drawers"
    for doc, _meta in drawers:
        assert _verbatim(doc, source), doc[:120]
    lost = _uncovered([d for d, _m in drawers], source)
    assert not lost, f"source text in no drawer: {lost[:80]!r}"


def test_coverage_sees_an_edge_loss():
    """Controls for _uncovered: a truncated drawer is still a span, but its lost edge is uncovered."""
    src = "> q1\nalpha beta\n\n> q2\ngamma"
    assert _uncovered(["> q1\nalpha beta", "> q2\ngamma"], src) == ""
    assert _uncovered(["> q1\nalpha bet", "> q2\ngamma"], src) == "a", "a lost last character"
    assert _uncovered(["q1\nalpha beta", "> q2\ngamma"], src) == "> ", "a lost marker"
    assert _uncovered(["> q1\nalpha", "beta", "> q2\ngamma"], src) == " ", "a lost space at a cut"


def test_paragraph_breaks_bound_is_only_whitespace():
    """The bound's reader changes whitespace at paragraph breaks and nothing else."""
    assert _paragraph_breaks("a\n\n\n\n  b") == "a\n\nb"
    assert _paragraph_breaks("a\nb\tc  d") == "a\nb\tc  d", (
        "single line breaks and inner spaces stay"
    )
    assert not _verbatim(_paragraph_breaks("a\n\nc"), _paragraph_breaks("a\n\n\nb\n\nc")), (
        "a dropped paragraph still fails"
    )


class _ParagraphBreakLost(AssertionError):
    """Raised only by the final check of the bound test, so its xfail cannot hide a setup failure (CodeRabbit)."""


@pytest.mark.xfail(
    raises=_ParagraphBreakLost,
    strict=True,
    reason="stated bound: the paragraph chunker rejoins paragraphs with one blank line",
)
def test_paragraph_breaks_are_kept_exactly(tmp_path):
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "session.jsonl"
    # two user turns: fewer than three quoted lines, so the paragraph chunker runs; short paragraphs are merged into
    # the drawer before them, where the break between them is rewritten
    reply = "\n\n\n".join(f"p{j}" for j in range(40)) + "\n\n" + "word " * 60
    _transcript(path, [("q", reply), ("q2", "short answer")])
    source = normalize(str(path)).replace("\x00", "")
    assert "\n\n\n" in source, "precondition: the rendered transcript keeps the longer breaks"
    mine_convos(str(convos), str(tmp_path / "palace"), wing="verbatim")
    drawers = _drawers(tmp_path / "palace")
    assert len(drawers) >= 1, "the mine filed drawers"
    assert all(_verbatim(_paragraph_breaks(d), _paragraph_breaks(source)) for d, _m in drawers), (
        "every drawer is verbatim apart from paragraph breaks"
    )
    lost = [d for d, _m in drawers if not _verbatim(d, source)]
    if lost:
        raise _ParagraphBreakLost(lost[0][:120])
