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
key so a placeholder is exercised; nothing real is read.
"""

from __future__ import annotations

import functools
import json
import os
import random
import re
import string
from pathlib import Path

import chromadb
import pytest
import yaml
from hypothesis import HealthCheck, given, seed, settings
from hypothesis import strategies as st

from mempalace.backends import _inproc_sqlite, _magic, reset_backends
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
    client = chromadb.PersistentClient(path=str(palace))
    try:
        got = client.get_collection("mempalace_drawers").get(include=["documents", "metadatas"])
    finally:
        client.close()
    return list(zip(got["documents"], got["metadatas"]))


def _per_example_release(test):
    """Release what each hypothesis example's palace holds open, once the example ends.

    For every palace database it touches, the process keeps an anchor connection
    (``mempalace.backends._inproc_sqlite``) and a header-probe connection
    (``mempalace.backends._magic``), and the backend keeps a client. The conftest releases them
    once per test; an example of a mining property mines a fresh palace, so without this a run of
    examples holds two more descriptors per example until the process runs out. Chroma's
    clients close first, then the connections kept beside them, the order those modules ask for.
    """

    @functools.wraps(test)
    def run(*args, **kwargs):
        try:
            return test(*args, **kwargs)
        finally:
            reset_backends()
            _inproc_sqlite.release_all()
            _magic.close_retained()

    return run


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
@given(st.lists(_doc, min_size=1, max_size=3))
@_per_example_release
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
@_per_example_release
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


def _open_files() -> int:
    return len(os.listdir("/proc/self/fd"))


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="counts open files through /proc")
def test_the_mining_examples_keep_the_open_files_bounded(tmp_path_factory):
    """Each example of the two mining properties mines a fresh palace. Every palace a process reads keeps open files
    until they are released, and the conftest releases them once per test, not per example: an unlucky run of
    examples ran the suite out of descriptors ("Too many open files"). Twenty examples of each property, run one
    after the other as hypothesis runs them, must leave the count where it was, within a small margin."""
    turns = [
        ("what did we decide about the bucket", "we chose the second option\n\nand wrote it down")
    ] * 2
    docs = ["alpha beta gamma delta\n\nsecond paragraph of the note"]
    convo = test_convo_mine_files_the_transcript_words.hypothesis.inner_test
    project = test_project_mine_files_the_source_words.hypothesis.inner_test
    convo(tmp_path_factory, turns)  # the first run loads what the process keeps for good
    project(tmp_path_factory, docs)
    before = _open_files()
    for _ in range(20):
        convo(tmp_path_factory, turns)
        project(tmp_path_factory, docs)
    grown = _open_files() - before
    assert grown <= 6, f"{grown} more open files after 40 mining examples"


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
