"""Verbatim always (CLAUDE.md): every drawer a miner files is the source's own words.

The property, for the project miner and the conversation miner: each drawer's text, with every redaction placeholder
read as "some non-empty text was here", is one contiguous span of the normalized source. "Normalized" is named per
miner and is the only change allowed:

- project files: the text as the miner reads it, stripped at both ends, NUL characters removed (the backends refuse
  NUL; mempalace.convo_miner._chunk_matches_stored names the same rule);
- conversations: ``mempalace.normalize.normalize(path)`` (the transcript rendered as ``> user`` / reply text), NUL
  characters removed. Bound: the exchange chunker trims the spaces at both ends of a ``>`` line; the generated turns
  have none there, so no test here sees it.

This is a membership check: a drawer that summarizes, reorders, joins non-adjacent text or adds words of its own fails
unless the result happens to equal another span of the source; it does not prove a drawer came from the place the
chunker chose. Coverage (the union of the drawers' possible places covers every character but line breaks) is checked
on the two fixed sources only. The generated mining properties check every drawer that is filed, and allow a mine
that files none; they check no coverage. Sources are generated at run time (hypothesis), including a fake AWS-shaped
key so a placeholder is exercised; nothing real is read. A generated source the redactor changes anywhere but that key
is never mined (_mined): a value it takes only in context is out of the matcher's reach.
"""

from __future__ import annotations

import json
import random
import re
import string
from pathlib import Path

import chromadb
import yaml
from hypothesis import HealthCheck, given, seed, settings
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


def _plain(text: str) -> bool:
    """The redactor changes nothing in ``text`` but the planted key."""
    return redact(text) == text.replace(_KEY, redact(_KEY))


def _mined(sources, *, one_text: bool = False):
    """The sources a mining property files: the draws of ``sources`` in which the redactor takes nothing but the planted
    key. A word that makes the text beside it a secret (a PIN word before a digit run, drawn at random or from the
    constants hypothesis reads out of the code under test) gives a value redacted only in context, which _verbatim's
    placeholder cannot stand for: the check would fail on the redactor's documented rule, not on the miner. So the
    generator never hands such a source to a mining property. ``one_text``: the draw is one source (a transcript's
    turns), judged joined, since a PIN word in one turn takes a digit run in the next."""

    def plain(draw) -> bool:
        texts = [t for item in draw for t in (item if isinstance(item, tuple) else (item,))]
        return _plain("\n".join(texts)) if one_text else all(_plain(t) for t in texts)

    return sources.filter(plain)


# A draw that failed on main, cut to the words that fail it: hypothesis also draws the string constants of the code
# under test, and "(?:PIN(?:" (a piece of a pattern in mempalace/redact.py) fits the word alphabet. The redactor reads
# "PIN" as a PIN word and takes every digit run near it, inside a word too ("3fVE" -> "[redacted code]fVE"): a value
# taken only in context, which a placeholder here can never stand for (see _verbatim's bound).
_PIN_DRAW = f"tx'Nfs 3fVE (?:PIN(?: 日本語 nbGtiCFPalrF z {_KEY} emoji🙂 R(V 7p 日本語"
_PLAIN_DRAW = f"tx'Nfs fVE (?:PIN nbGtiCFPalrF z {_KEY} emoji🙂 R(V p 日本語 café naïve tab\there"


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
    """One contiguous span of the source, each placeholder standing for a span the redactor replaces with it.

    This is membership: the drawer occurs somewhere in the source. It does not prove the drawer came from the place
    the chunker chose; a corrupted drawer equal to another span of the source passes (repeated text makes that
    easy). Bound: a placeholder's value is read as one whitespace-free token that the redactor replaces wholly and on
    its own, and only the first token allocation the regex finds at a position is tried; a value with whitespace, one
    redacted only in context (an assignment's value), or adjacent placeholders may not match. The generated sources
    use a bare fake key, which matches."""
    return bool(_spans(drawer, source))


def _spans(drawer: str, source: str) -> list[tuple[int, int]]:
    """The places this matcher accepts the drawer in the source, as (start, end): at each position only the first
    token allocation is tried (see _verbatim's bound), so a valid place with an unusual placeholder layout can be
    missed."""
    pattern, placeholders = _pattern(drawer)
    out = []
    for m in pattern.finditer(source):
        whole, spans = m.group(1), m.groups()[1:]
        if all(_stands_for(span, ph) for span, ph in zip(spans, placeholders)):
            out.append((m.start(), m.start() + len(whole)))
    return out


def _uncovered(drawers: list[str], source: str) -> str:
    """The source characters that no possible place of any drawer covers, every line break excepted.

    A union over possible places, not occurrence-preserving: one stored copy of repeated text covers every
    occurrence, and any line break counts as a legitimate boundary. Over the places _spans accepts, the union errs
    toward covered; a place _spans misses (its bound) can show as a loss. It catches what "is a span" cannot: text
    lost at a drawer's edge (a truncated drawer is still a span).
    The fixed sources are made of unique lines so each drawer has one place there."""
    seen = bytearray(len(source))
    for d in drawers:
        for a, b in _spans(d, source):
            seen[a:b] = b"\x01" * (b - a)
    return "".join(ch for i, ch in enumerate(source) if not seen[i] and ch != "\n")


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
@given(_mined(st.lists(_doc, min_size=1, max_size=3)))
def test_project_mine_files_the_source_words(tmp_path_factory, docs):
    _check_project_mine(tmp_path_factory.mktemp("proj"), docs)


def _check_project_mine(tmp: Path, docs: list) -> None:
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


def test_the_pinned_draw_is_taken_in_context():
    """Precondition of the test below: the pinned draw is one the redactor takes beyond the planted key."""
    assert "[redacted code]" in redact(_PIN_DRAW)
    assert "[redacted code]" not in redact(_PLAIN_DRAW)
    assert not _plain(_PIN_DRAW) and _plain(_PLAIN_DRAW)


@settings(
    max_examples=4,
    deadline=None,
    database=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(_mined(st.sampled_from([[_PIN_DRAW], [_PLAIN_DRAW]])))
def test_a_draw_the_redactor_takes_in_context_is_never_mined(tmp_path_factory, docs):
    """The pinned draw, as the generator hands sources to the mining property: it must never get there."""
    _check_project_mine(tmp_path_factory.mktemp("pin"), docs)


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
# that check is suppressed here, since large transcripts are the point of this strategy.
# A turn is never blank: one line (or paragraph) with a word is put among the others at a drawn place, so no
# filter throws draws away (test_transcript_turns_are_drawn_non_blank_not_filtered)
_word_line = st.lists(_word, min_size=1, max_size=25).map(" ".join)
_filled_para = st.tuples(st.lists(_line, max_size=11), st.integers(0, 11), _word_line).map(
    lambda t: "\n".join(t[0][: t[1]] + [t[2]] + t[0][t[1] :])
)
_filled_doc = st.tuples(st.lists(_para, max_size=11), st.integers(0, 11), _filled_para).map(
    lambda t: "\n\n".join(t[0][: t[1]] + [t[2]] + t[0][t[1] :])
)
_TURNS = st.lists(st.tuples(_filled_para, _filled_doc), min_size=2, max_size=8)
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


def test_transcript_turns_are_drawn_non_blank_not_filtered():
    """A blank turn is never drawn, rather than drawn and thrown away.

    The turn strategy filtered out blank paragraphs and documents (``_line`` may have no words). Under
    --hypothesis-show-statistics at 200 examples, those filters gave up on about one draw in eleven (22 of 257;
    the redactor filter in ``_mined`` rejected none of 400), and a run of such give-ups is what
    Hypothesis's filter_too_much health check stops on. The rest of the invalid draws run past the entropy
    cap (data_too_large, suppressed above). Built non-blank, the turns need no filter.
    """
    assert ".filter(" not in repr(_TURNS), "the turn strategy filters its draws"

    @seed(0)
    @settings(_CONVO_SETTINGS, database=None, max_examples=50)
    @given(_TURNS)
    def draw(turns):
        assert all(user.strip() and reply.strip() for user, reply in turns)

    draw()


@_CONVO_SETTINGS
@given(_mined(_TURNS, one_text=True))
def test_convo_mine_files_the_transcript_words(tmp_path_factory, turns):
    tmp = tmp_path_factory.mktemp("convo")
    convos = tmp / "convos"
    convos.mkdir()
    path = convos / "session.jsonl"
    _transcript(path, turns)
    source = normalize(str(path)).replace("\x00", "")
    mine_convos(str(convos), str(tmp / "palace"), wing="verbatim")
    palace = tmp / "palace"
    if not (palace.exists() and any(palace.iterdir())):
        return
    for doc, _meta in _drawers(palace):
        assert _verbatim(doc, source), f"drawer not verbatim from the transcript: {doc[:120]!r}"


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


def test_paragraph_breaks_are_kept_exactly(tmp_path):
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "session.jsonl"
    # two user turns: fewer than three quoted lines, so the paragraph chunker runs; short paragraphs are merged into
    # the drawer before them, with the break between them as it stood
    gaps = ("\n\n", "\n\n\n", "\n \n\n", "\n\n    ", "  \n\n\t", "\n\n\n- ")
    reply = "".join(f"p{j}{gaps[j % len(gaps)]}" for j in range(40)) + "end\n\n" + "word " * 60
    _transcript(path, [("q", reply), ("q2", "short answer")])
    source = normalize(str(path)).replace("\x00", "")
    assert all(gap in source for gap in gaps), (
        "precondition: the rendered transcript keeps the breaks"
    )
    mine_convos(str(convos), str(tmp_path / "palace"), wing="verbatim")
    drawers = _drawers(tmp_path / "palace")
    assert len(drawers) >= 1, "the mine filed drawers"
    lost = [d for d, _m in drawers if not _verbatim(d, source)]
    assert not lost, f"a paragraph break was rewritten: {lost[0][:120]!r}"
    assert _uncovered([d for d, _m in drawers], source).strip(" \t") == ""
