"""Sensitive transcript chunks go to the private collection, never the drawers collection (#588).

A marked chunk, and every chunk continuing its tool output, is filed
verbatim into ``PRIVATE_COLLECTION_NAME``. A drawer filed before the marker
was known is moved on the next mine, and a re-mine of the growing session
classifies the same chunks the same way.
"""

import os

import chromadb
import pytest

import mempalace.convo_miner as convo_miner
from mempalace.sensitive import (
    SensitiveMarkersUnavailable,
    configured_markers,
    displaced_private_flags,
    sensitive_chunk_flags,
)

SECRET = "ZEBRAFISHLEDGER"


def test_flags_mark_the_chunk_and_its_continuation_only():
    chunks = [
        "> what is in the folder?\n[Bash] ls ~/notes\n→ a.md b.md",
        "[Bash] cat ~/private/budget.txt\n→ first line of the private file",
        f"more private output {SECRET}\nstill the same output",
        "end of that output\n[Bash] date\n→ Tue",
        "[Bash] uptime\n→ up 3 days",
        "> next question",
    ]
    assert sensitive_chunk_flags(chunks) == [False, True, True, True, False, False]
    # The "> next question" chunk is not held: a tool call ended the block before it.


def test_only_a_column_zero_tool_call_ends_a_continuation():
    chunks = [
        "[Read /home/jp/private/x.md]\n→ private start",
        "> a line quoted inside the private file",
        "  [Bash] an indented line inside the private file",
        "> a new question from the user\n[Bash] date\n→ Tue",
        "[Bash] uptime\n→ up",
    ]
    assert sensitive_chunk_flags(chunks) == [True, True, True, True, False]


def test_a_continuation_chunk_starting_with_a_tool_call_shape_stays_private():
    # The boundary may have split a line, so "[Bash]" there may be file content.
    chunks = ["[Read ~/private/x]\n→ private text: ", "[Bash] embedded file content\nSECRET"]
    assert sensitive_chunk_flags(chunks) == [True, True]


def test_config_markers_extend_the_defaults():
    assert sensitive_chunk_flags(["[Bash] cat ~/acme-call.txt"], ["acme-call"]) == [True]
    assert sensitive_chunk_flags(["[Bash] cat ~/acme-call.txt"]) == [False]


def test_a_call_id_alone_is_not_a_marker():
    # Reports link calls by id (the rule since 2026-10-27); only a paste is sensitive.
    assert sensitive_chunk_flags(["see call out-20261027-184316-e4fe on the Calls tab"]) == [False]
    assert sensitive_chunk_flags(['{"role": "user", "t": 1.2, "text": "hello"}']) == [True]


def test_a_marker_split_across_chunks_is_found():
    chunks = ["> read it\n[Bash] cat ~/pri", "vate/budget.txt\n→ the secret", "more of it"]
    # The chunk the marker starts in is marked too.
    assert sensitive_chunk_flags(chunks) == [True, True, True]


def test_a_match_spanning_the_boundary_marks_both_chunks():
    chunks = ["> q\nBEGIN\nsecret payload\nEN", "D\ncontinuation\n[Bash] date", "[Bash] ls\n→ x"]
    assert sensitive_chunk_flags(chunks, ["BEGIN\\n[\\s\\S]*END"]) == [True, True, False]


def test_a_multiline_config_marker_carries_from_its_real_end():
    chunks = ["[Bash] one\n[Bash] two\nBEGIN\nSECRET\nprivate output", "still private"]
    assert sensitive_chunk_flags(chunks, ["BEGIN\nSECRET"]) == [True, True]


def test_bad_markers_and_an_unreadable_config_fail_closed(tmp_path, monkeypatch):
    with pytest.raises(SensitiveMarkersUnavailable):
        sensitive_chunk_flags(["x"], ["(unclosed"])
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    (cfg / "config.json").write_text('{"sensitive_markers": ["acme-call"]}')
    assert configured_markers() == ("acme-call",)
    for bad in ('"acme-call"', '["ok", 3]', '[""]'):
        (cfg / "config.json").write_text('{"sensitive_markers": %s}' % bad)
        with pytest.raises(SensitiveMarkersUnavailable):
            configured_markers()
    (cfg / "config.json").write_text("{not json")
    with pytest.raises(SensitiveMarkersUnavailable):
        configured_markers()


def test_no_palace_path_raises_instead_of_dropping():
    item = ({"content": "x", "chunk_index": 0}, "general", "id-0")
    with pytest.raises(RuntimeError, match="no palace path"):
        convo_miner._file_sensitive_chunks(None, "/s", [item], "w", "a", "exchange", None)
    convo_miner._file_sensitive_chunks(None, "/s", [], "w", "a", "exchange", None)


def _transcript(extra=""):
    filler = "the private file goes on " * 60
    return (
        "> Please check the notes folder for me.\n"
        "[Bash] ls ~/notes\n→ a.md b.md\nThe notes folder holds two files.\n\n"
        "> Now read the budget file.\n"
        f"[Bash] cat ~/private/budget.txt\n→ {filler}\n{SECRET} appears here\n{filler}\n"
        "[Bash] date\n→ Tue Oct 27\nDone reading.\n\n"
        "> Thanks, what is the weather like today?\n"
        "It is sunny and mild in the forecast for the afternoon.\n" + extra
    )


def _docs(palace, name):
    client = chromadb.PersistentClient(path=palace)
    try:
        return client.get_collection(name).get(include=["documents"])["documents"]
    except Exception:
        return []


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(tmp_path / "config"))
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "session.txt"
    path.write_text(_transcript())
    return convos, path, str(tmp_path / "palace")


def test_mine_files_the_sensitive_chunks_privately(session):
    convos, _path, palace = session
    convo_miner.mine_convos(str(convos), palace, wing="w")
    shared = _docs(palace, "mempalace_drawers")
    private = _docs(palace, "mempalace_private_drawers")
    assert any("sunny and mild" in d for d in shared)
    assert any("notes folder holds two files" in d for d in shared)
    assert not any(SECRET in d or "private file goes on" in d for d in shared)
    assert any(SECRET in d for d in private)


def test_a_shared_copy_is_moved_and_a_remine_keeps_it_private(session, monkeypatch):
    convos, path, palace = session
    # Mined before the marker was known: everything lands in the drawers collection.
    with monkeypatch.context() as m:
        m.setattr(
            convo_miner,
            "sensitive_chunk_flags",
            lambda contents, extra=(): [False] * len(list(contents)),
        )
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert any(SECRET in d for d in _docs(palace, "mempalace_drawers"))

    path.write_text(_transcript("\n> One more question about lunch.\nSandwiches are fine.\n"))
    os.utime(path, (os.path.getmtime(path) + 5,) * 2)
    convo_miner.mine_convos(str(convos), palace, wing="w")
    shared = _docs(palace, "mempalace_drawers")
    assert not any(SECRET in d for d in shared)
    assert any("Sandwiches are fine" in d for d in shared)
    assert sum(SECRET in d for d in _docs(palace, "mempalace_private_drawers")) == 1


def test_a_private_filing_failure_leaves_the_shared_drawers_untouched(session, monkeypatch, capsys):
    convos, path, palace = session
    real_flags = convo_miner.sensitive_chunk_flags
    with monkeypatch.context() as m:
        m.setattr(
            convo_miner,
            "sensitive_chunk_flags",
            lambda contents, extra=(): [False] * len(list(contents)),
        )
        convo_miner.mine_convos(str(convos), palace, wing="w")
    before = sorted(_docs(palace, "mempalace_drawers"))
    assert any(SECRET in d for d in before)

    calls = []

    def boom(*args, **kwargs):
        calls.append(args[1])
        raise RuntimeError("private collection unavailable")

    os.utime(path, (os.path.getmtime(path) + 5,) * 2)
    with monkeypatch.context() as m:
        m.setattr(convo_miner, "_file_sensitive_chunks", boom)
        with pytest.raises(Exception) as excinfo:
            convo_miner.mine_convos(str(convos), palace, wing="w")
    from mempalace.palace import MineFileErrors

    assert calls == [str(path.resolve())] or calls == [str(path)]
    assert isinstance(excinfo.value, MineFileErrors)
    assert "private filing failed" in capsys.readouterr().err
    assert sorted(_docs(palace, "mempalace_drawers")) == before

    # The retry, with the private collection back, moves the chunk.
    assert convo_miner.sensitive_chunk_flags is real_flags
    os.utime(path, (os.path.getmtime(path) + 5,) * 2)
    convo_miner.mine_convos(str(convos), palace, wing="w")
    assert not any(SECRET in d for d in _docs(palace, "mempalace_drawers"))
    assert any(SECRET in d for d in _docs(palace, "mempalace_private_drawers"))


def test_a_hand_moved_chunk_stays_private_on_every_remine(tmp_path, monkeypatch):
    from mempalace.palace import PRIVATE_COLLECTION_NAME, get_collection

    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(tmp_path / "config"))
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "relay.txt"
    relay = (
        "> How did the call go?\nThey said the appointment moved to Thursday at noon, unmarked.\n\n"
    )
    path.write_text(relay + "> And the weather?\nSunny all afternoon.\n")
    palace = str(tmp_path / "palace")
    convo_miner.mine_convos(str(convos), palace, wing="w")
    shared = get_collection(palace)
    got = shared.get(include=["documents", "metadatas"])
    moved = [
        (i, d, m)
        for i, d, m in zip(got["ids"], got["documents"], got["metadatas"])
        if "Thursday" in d
    ]
    assert moved
    private = get_collection(palace, collection_name=PRIVATE_COLLECTION_NAME)
    private.upsert(
        ids=[i for i, _d, _m in moved],
        documents=[d for _i, d, _m in moved],
        metadatas=[m for _i, _d, m in moved],
    )
    shared.delete(ids=[i for i, _d, _m in moved])

    for extra in ("> Lunch?\nSandwiches.\n", "> Dinner?\nSoup.\n"):
        path.write_text(path.read_text() + "\n" + extra)
        os.utime(path, (os.path.getmtime(path) + 5,) * 2)
        convo_miner.mine_convos(str(convos), palace, wing="w")
        assert not any("Thursday" in d for d in _docs(palace, "mempalace_drawers"))
        assert any("Thursday" in d for d in _docs(palace, "mempalace_private_drawers"))
    assert any("Soup" in d for d in _docs(palace, "mempalace_drawers"))


def _move_by_hand(palace, index, text, drawers=None):
    """File ``text`` privately under the id of drawer ``index``, as a move by hand made before a
    re-chunk left it, and take every drawer up to the end of that text out of shared (the
    first ``drawers`` ones when ``text`` is redacted and cannot be compared)."""
    from mempalace.palace import PRIVATE_COLLECTION_NAME, get_collection

    shared = get_collection(palace)
    got = shared.get(include=["documents", "metadatas"])
    rows = {m["chunk_index"]: (i, m) for i, m in zip(got["ids"], got["metadatas"])}
    drawer_id, meta = rows[index]
    get_collection(palace, collection_name=PRIVATE_COLLECTION_NAME).upsert(
        ids=[drawer_id], documents=[text], metadatas=[meta]
    )
    if drawers:
        gone = [rows[n][0] for n in range(index, index + drawers)]
    else:
        squeezed = "".join(text.split())
        gone = [i for i, d in zip(got["ids"], got["documents"]) if "".join(d.split()) in squeezed]
    shared.delete(ids=gone)


def _mine_text(tmp_path, monkeypatch, text):
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(tmp_path / "config"))
    convos = tmp_path / "convos"
    convos.mkdir(exist_ok=True)
    path = convos / "relay.txt"
    grown = path.exists()
    path.write_text(text)
    if grown:
        os.utime(path, (os.path.getmtime(path) + 5,) * 2)
    palace = str(tmp_path / "palace")
    convo_miner.mine_convos(str(convos), palace, wing="w")
    return palace


def test_private_text_stays_private_when_its_chunk_boundary_moves(tmp_path, monkeypatch):
    # Filed when a short paragraph was joined with one blank line: 786 + 2 + 12 = 800 fits one
    # drawer. Joined as written (three line breaks) it is 801, so the note is a drawer of its own.
    text = "a" * 786 + "\n\n\nprivate_note"
    palace = _mine_text(tmp_path, monkeypatch, text)
    _move_by_hand(palace, 0, "a" * 786 + "\n\nprivate_note")

    later = "A later paragraph that is long enough to be a drawer of its own."
    for extra in ("\n\n" + later, "\n\n" + later + "\n\nAnd " + later):
        _mine_text(tmp_path, monkeypatch, text + extra)
        shared = _docs(palace, "mempalace_drawers")
        assert not any("private_note" in d or "aaaa" in d for d in shared)
        private = _docs(palace, "mempalace_private_drawers")
        assert any("private_note" in d for d in private)
        assert any("aaaa" in d for d in private)
        assert any(later in d for d in shared)


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_re_mine_into_fewer_chunks_leaves_no_higher_drawer(tmp_path, monkeypatch, by_hand):
    # Filed one drawer per paragraph; the chunker now joins the short ones to the long one.
    text = "a" * 100 + "".join(f"\n\nshort note {n}" for n in range(5))
    with monkeypatch.context() as m:
        m.setattr(
            convo_miner,
            "chunk_exchanges",
            lambda content, **_kw: [
                {"content": part, "chunk_index": n} for n, part in enumerate(content.split("\n\n"))
            ],
        )
        palace = _mine_text(tmp_path, monkeypatch, text)
    assert len(_docs(palace, "mempalace_drawers")) == 6
    if by_hand:
        _move_by_hand(palace, 5, "short note 4")

    later = "A later paragraph that is long enough to be a drawer of its own."
    _mine_text(tmp_path, monkeypatch, text + "\n\n" + later)
    shared, private = _docs(palace, "mempalace_drawers"), []
    if by_hand:
        private = _docs(palace, "mempalace_private_drawers")
    assert sorted(shared + private) == sorted([text, later])
    assert private == ([text] if by_hand else [])


def test_private_text_filed_redacted_is_followed_too(tmp_path, monkeypatch):
    # The stored copy holds the placeholder, the transcript the value.
    from mempalace.redact import redact

    token = "ghp_" + "A1b2C3d4E5" * 3 + "F6g7H8"
    first = "The relay said " + token + " " + "b" * 700
    old = first + "\n\n" + "short note"
    assert redact(old) != old
    text = first + "\n\n\n" + " " * 60 + "short note"
    palace = _mine_text(tmp_path, monkeypatch, text)
    _move_by_hand(palace, 0, redact(old))

    _mine_text(
        tmp_path, monkeypatch, text + "\n\n" + "A later paragraph, long enough for a drawer."
    )
    shared = _docs(palace, "mempalace_drawers")
    assert not any("short note" in d or "relay said" in d for d in shared)
    assert any("later paragraph" in d for d in shared)


_NOTE_TEXT = (
    "a" * 786 + "\n\n\nprivate_note"
)  # two chunks; one drawer when joined with one blank line
_LATER = "A later paragraph that is long enough to be a drawer of its own."


def _assert_the_note_is_private(palace):
    shared = _docs(palace, "mempalace_drawers")
    assert not any("private_note" in d or "aaaa" in d for d in shared)
    assert any(_LATER in d for d in shared)
    private = _docs(palace, "mempalace_private_drawers")
    assert any("private_note" in d for d in private) and any("aaaa" in d for d in private)


@pytest.mark.parametrize("fails_at", [1, 2])
def test_a_retry_after_a_failed_private_batch_still_follows_the_text(
    tmp_path, monkeypatch, fails_at
):
    # The retry knows the moved text by the stored row alone, so no batch may replace that row
    # before every chunk the text moved to is filed.
    import mempalace.palace as palace_module

    palace = _mine_text(tmp_path, monkeypatch, _NOTE_TEXT)
    _move_by_hand(palace, 0, "a" * 786 + "\n\nprivate_note")
    real, calls = palace_module.get_collection, []

    class Failing:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def upsert(self, **kwargs):
            calls.append(kwargs["ids"])
            if len(calls) == fails_at:
                raise RuntimeError("the private collection went away")
            return self._inner.upsert(**kwargs)

    def get_collection(*args, **kwargs):
        got = real(*args, **kwargs)
        private = kwargs.get("collection_name") == palace_module.PRIVATE_COLLECTION_NAME
        return Failing(got) if private else got

    text = _NOTE_TEXT + "\n\n" + _LATER
    with monkeypatch.context() as m:
        m.setattr(convo_miner, "DRAWER_UPSERT_BATCH_SIZE", 1)
        m.setattr(palace_module, "get_collection", get_collection)
        with pytest.raises(palace_module.MineFileErrors):
            _mine_text(tmp_path, monkeypatch, text)
    assert len(calls) == fails_at
    assert not any("private_note" in d for d in _docs(palace, "mempalace_drawers"))

    _mine_text(tmp_path, monkeypatch, text)
    _assert_the_note_is_private(palace)


def test_a_bounded_pass_does_not_shorten_the_private_text_the_next_one_follows(
    tmp_path, monkeypatch
):
    palace = _mine_text(tmp_path, monkeypatch, _NOTE_TEXT)
    old = "a" * 786 + "\n\nprivate_note"
    _move_by_hand(palace, 0, old)
    text = _NOTE_TEXT + "\n\n" + _LATER
    with monkeypatch.context() as m:
        m.setattr(
            convo_miner,
            "_read_transcript_bounded",
            lambda *_a: (("a" * 786, None), True, None),  # the read stops before the note
        )
        _mine_text(tmp_path, monkeypatch, text)
    assert _docs(palace, "mempalace_private_drawers") == [old]

    _mine_text(tmp_path, monkeypatch, text)
    _assert_the_note_is_private(palace)


def test_a_bounded_pass_still_files_private_text_that_grew(tmp_path, monkeypatch):
    palace = _mine_text(tmp_path, monkeypatch, "a" * 100)
    _move_by_hand(palace, 0, "a" * 100)
    grown = "a" * 100 + "\n\nprivate_note"
    with monkeypatch.context() as m:
        m.setattr(convo_miner, "_read_transcript_bounded", lambda *_a: ((grown, None), True, None))
        _mine_text(tmp_path, monkeypatch, grown + "\n\n" + _LATER)
    assert _docs(palace, "mempalace_private_drawers") == [grown]


def test_private_text_is_followed_when_a_boundary_splits_its_redacted_value(tmp_path, monkeypatch):
    # The indentation is kept now, so the chunk ends 20 characters earlier in the text: inside the value.
    from mempalace.redact import redact

    token = "ghp_" + "A1b2C3d4E5" * 3 + "F6g7H8"
    first = "x" * 745 + ":" + token
    old = first + "\n\nprivate_note"
    assert len(old) == 800 and redact(old) != old
    text = " " * 20 + old
    palace = _mine_text(tmp_path, monkeypatch, text)
    _move_by_hand(palace, 0, redact(old), drawers=2)
    assert _docs(palace, "mempalace_drawers") == []

    _mine_text(tmp_path, monkeypatch, text + "\n\n" + _LATER)
    shared = _docs(palace, "mempalace_drawers")
    assert not any("private_note" in d or "xxxx" in d for d in shared)
    assert any(_LATER in d for d in shared)


_KEPT = "a private line about the clinic visit"  # 31 characters without its spaces


@pytest.mark.parametrize(
    "stored, chunks, flags",
    [
        # the value lies across a boundary; the rest of the text is in the second chunk
        (
            f"{_KEPT} [redacted code]\nnote",
            ["other", f"{_KEPT} 12", "34\nnote", "end"],
            [0, 1, 1, 0],
        ),
        # no line is long enough to be followed alone, the text as a whole is
        (
            "the clinic visit\nwas moved to [redacted code]\nby the nurse",
            ["other", "the clinic visit\nwas moved to 12", "34\nby the nurse", "end"],
            [0, 1, 1, 0],
        ),
        # two values, and a chunk that holds nothing but part of one
        (
            f"{_KEPT} [redacted github sha256:0a1b2c3d] and [redacted custom] ends",
            [f"{_KEPT} ab", "cd", "ef and x", "y ends", "other"],
            [1, 1, 1, 1, 0],
        ),
        # the text begins, or ends, with the value: its half in the next chunk is private too
        (f"[redacted code] {_KEPT}", ["other", "12", f"34 {_KEPT}"], [0, 1, 1]),
        (f"{_KEPT} [redacted code]", [f"{_KEPT} 12", "34", "other"], [1, 1, 0]),
        # but not a chunk the value cannot reach
        (f"[redacted code] {_KEPT}", ["other", f"{'z' * 201}{_KEPT}"], [0, 1]),
        (f"{_KEPT} [redacted code]", [f"{_KEPT}{'z' * 201}", "other"], [1, 0]),
        # a short last piece that also stands inside the value: the farther one is meant
        (f"{_KEPT} [redacted code] ok", [f"{_KEPT} 1ok2", "34 ok", "other"], [1, 1, 0]),
        # the same opening stands earlier without the rest
        (
            f"{_KEPT} [redacted code] note",
            [f"{_KEPT} {'z' * 9000}", f"{_KEPT} 12", "34 note"],
            [0, 1, 1],
        ),
        # edited since: a long line is followed around its value
        (f"gone\n{_KEPT} [redacted code] still", [f"new {_KEPT} 1", "2 still", "other"], [1, 1, 0]),
        # not this text: a piece is missing, or stands before the others, or too far on
        (f"{_KEPT} [redacted code] note", [f"{_KEPT} 12", "34 other"], [0, 0]),
        (f"{_KEPT} [redacted code] note", ["note", f"{_KEPT} 12"], [0, 0]),
        (f"{_KEPT} [redacted code] note", [f"{_KEPT} 12", "z" * 9000, "note"], [0, 0, 0]),
        # too little text around the value to know it by
        ("> [redacted code] ok", ["> yes", "ok"], [0, 0]),
        ("[redacted code]", ["one", "two"], [0, 0]),
    ],
)
def test_private_text_is_followed_around_a_split_value(monkeypatch, stored, chunks, flags):
    import mempalace.redact as redact_module

    monkeypatch.setattr(redact_module, "redact", lambda text: text)  # a half of a value has no rule
    ids = [str(n) for n in range(1, len(chunks) + 1)]
    assert displaced_private_flags({"0": stored}, ids, chunks) == [bool(f) for f in flags]


def test_displaced_text_marks_each_chunk_that_holds_part_of_it():
    chunks = ["one two", "three  four", "five six", "seven"]
    assert displaced_private_flags({"0": "two\n\nthree"}, ["0", "1", "2", "3"], chunks) == [
        True,
        True,
        False,
        False,
    ]


def test_private_text_still_in_its_own_chunk_marks_no_other():
    # The same words in another chunk were filed shared on purpose: only a move follows the text.
    chunks = ["the same words", "the same words", "other"]
    assert displaced_private_flags({"0": "the same words"}, ["0", "1", "2"], chunks) == [False] * 3


def test_private_text_filed_redacted_and_not_moved_marks_no_other(monkeypatch):
    import mempalace.redact as redact_module

    real, seen = redact_module.redact, []
    chunk = "The relay said ghp_" + "A1b2C3d4E5" * 3 + "F6g7H8 and a longer line of plain words"
    chunks = [chunk, chunk, *["other"] * 50]
    private = {"0": real(chunk)}
    assert private["0"] != chunk
    monkeypatch.setattr(redact_module, "redact", lambda text: seen.append(text) or real(text))
    ids = [str(n) for n in range(len(chunks))]
    assert displaced_private_flags(private, ids, chunks) == [False] * len(chunks)
    # An unmoved drawer costs its own chunk's redaction, not the whole transcript's, every pass.
    assert seen == [chunk]


def test_private_text_filed_unredacted_is_followed_when_all_its_lines_are_short(monkeypatch):
    # A copy from before its value had a rule: the chunks as a write would redact them no longer hold it, and
    # no line of it is long enough to be followed alone.
    import mempalace.redact as redact_module

    monkeypatch.setattr(redact_module, "redact", lambda text: text.replace("4711", "[redacted]"))
    chunks = ["an unrelated opening", "call at noon", "the code is 4711", "other"]
    private = {"0": "call at noon\n\nthe code is 4711"}
    assert displaced_private_flags(private, ["0", "1", "2", "3"], chunks) == [
        False,
        True,
        True,
        False,
    ]


def test_private_text_edited_since_is_followed_by_its_long_lines():
    line = "the appointment moved to Thursday at noon"
    chunks = ["an unrelated opening", f"edited\n{line}", "ok"]
    private = {"0": f"original\n{line}\nok"}
    assert displaced_private_flags(private, ["0", "1", "2"], chunks) == [False, True, False]


def test_a_palace_without_a_private_collection_mines_normally(session):
    convos, path, palace = session
    path.write_text("> Plain question?\nPlain answer with nothing private in it at all.\n")
    convo_miner.mine_convos(str(convos), palace, wing="w")
    assert any("Plain answer" in d for d in _docs(palace, "mempalace_drawers"))
    assert _docs(palace, "mempalace_private_drawers") == []


def test_a_shared_copy_moved_private_goes_even_when_the_shared_write_fails(session, monkeypatch):
    """Security review of the 2026-11-17 fix: stale drawers now go only after the write, except the shared copies
    of chunks this pass filed privately: those leave the shared collection at once, even if the write then fails."""
    from mempalace.palace import MineFileErrors

    convos, path, palace = session
    with monkeypatch.context() as m:
        m.setattr(
            convo_miner,
            "sensitive_chunk_flags",
            lambda contents, extra=(): [False] * len(list(contents)),
        )
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert any(SECRET in d for d in _docs(palace, "mempalace_drawers"))

    path.write_text(_transcript("\n> One more question about lunch.\nSandwiches are fine.\n"))
    os.utime(path, (os.path.getmtime(path) + 5,) * 2)

    def boom(*_a, **_k):
        raise RuntimeError("canceling statement due to statement timeout")

    monkeypatch.setattr(convo_miner, "assert_no_collisions", boom)
    with pytest.raises((MineFileErrors, RuntimeError)):
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert not any(SECRET in d for d in _docs(palace, "mempalace_drawers")), (
        "sensitive text left in shared"
    )
    assert any(SECRET in d for d in _docs(palace, "mempalace_private_drawers"))


def test_private_orphans_are_returned_not_deleted(session):
    """xreview r2 finding 2: _file_sensitive_chunks no longer deletes the private rows the pass stops filing there;
    it hands them back, and the caller deletes them only once the shared write has succeeded."""
    convos, path, palace = session
    convo_miner.mine_convos(str(convos), palace, wing="w")
    before = _docs(palace, "mempalace_private_drawers")
    assert before
    orphans = convo_miner._file_sensitive_chunks(palace, str(path), [], "w", "a", "exchange", None)
    assert orphans, "the private rows no longer planned private are returned"
    assert _docs(palace, "mempalace_private_drawers") == before, "returned, not deleted"


def test_shared_copies_go_even_when_the_shared_prefetch_fails(session, monkeypatch):
    """xreview r3 finding 4: the shared copies of the chunks just filed privately leave the shared collection by id,
    before the shared prefetch, so a prefetch failure cannot keep them searchable."""
    from mempalace.palace import MineFileErrors

    convos, path, palace = session
    with monkeypatch.context() as m:
        m.setattr(
            convo_miner,
            "sensitive_chunk_flags",
            lambda contents, extra=(): [False] * len(list(contents)),
        )
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert any(SECRET in d for d in _docs(palace, "mempalace_drawers"))

    path.write_text(_transcript("\n> One more question about lunch.\nSandwiches are fine.\n"))
    os.utime(path, (os.path.getmtime(path) + 5,) * 2)
    real = convo_miner._source_file_stored_documents
    real_file = convo_miner._file_sensitive_chunks
    filed = []

    def file_privately(*a, **k):
        out = real_file(*a, **k)
        filed.append(True)
        return out

    def prefetch(collection, source_file, extract_mode):
        if not filed:  # the private collection's own reads, before and during the private filing
            return real(collection, source_file, extract_mode)
        raise RuntimeError("canceling statement due to statement timeout")

    monkeypatch.setattr(convo_miner, "_file_sensitive_chunks", file_privately)
    monkeypatch.setattr(convo_miner, "_source_file_stored_documents", prefetch)
    with pytest.raises((MineFileErrors, RuntimeError)):
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert not any(SECRET in d for d in _docs(palace, "mempalace_drawers")), (
        "sensitive text left in shared"
    )
    assert any(SECRET in d for d in _docs(palace, "mempalace_private_drawers"))


def test_a_rekeyed_old_shared_copy_of_sensitive_text_goes_at_once(session, monkeypatch):
    """xreview r3 finding 3: an old shared copy under an id a re-key retired is not matched by the new sensitive
    ids; its own stored text is marked, so it leaves the shared collection at once, even if the write then fails."""
    from mempalace.palace import MineFileErrors

    convos, path, palace = session
    with monkeypatch.context() as m:
        m.setattr(
            convo_miner,
            "sensitive_chunk_flags",
            lambda contents, extra=(): [False] * len(list(contents)),
        )
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert any(SECRET in d for d in _docs(palace, "mempalace_drawers"))

    real_id = convo_miner.make_convo_drawer_id
    monkeypatch.setattr(
        convo_miner, "make_convo_drawer_id", lambda *a, **k: real_id(*a, **k) + "_rekeyed"
    )
    path.write_text(_transcript("\n> One more question about lunch.\nSandwiches are fine.\n"))
    os.utime(path, (os.path.getmtime(path) + 5,) * 2)

    def boom(*_a, **_k):
        raise RuntimeError("canceling statement due to statement timeout")

    monkeypatch.setattr(convo_miner, "assert_no_collisions", boom)
    with pytest.raises((MineFileErrors, RuntimeError)):
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert not any(SECRET in d for d in _docs(palace, "mempalace_drawers")), (
        "a re-keyed sensitive copy stayed"
    )
    assert any(SECRET in d for d in _docs(palace, "mempalace_private_drawers"))
    assert any("notes folder holds two files" in d for d in _docs(palace, "mempalace_drawers")), (
        "non-sensitive lost"
    )


def test_a_rekeyed_sensitive_orphan_is_moved_with_its_own_text(session, monkeypatch):
    """xreview r4 finding 1: a marked orphan whose own text the pass did not file privately (the transcript now holds
    different text) is moved into the private collection with its own text before it leaves shared, so a later write
    failure cannot lose it."""
    from mempalace.palace import MineFileErrors

    convos, path, palace = session
    with monkeypatch.context() as m:
        m.setattr(
            convo_miner,
            "sensitive_chunk_flags",
            lambda contents, extra=(): [False] * len(list(contents)),
        )
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert any(SECRET in d for d in _docs(palace, "mempalace_drawers"))

    real_id = convo_miner.make_convo_drawer_id
    monkeypatch.setattr(
        convo_miner, "make_convo_drawer_id", lambda *a, **k: real_id(*a, **k) + "_rekeyed"
    )
    # the secret line itself is gone from the transcript now: the pass files other private text, not this one
    path.write_text(
        _transcript().replace(f"{SECRET} appears here", "OTHER_PRIVATE_TEXT appears here")
    )
    os.utime(path, (os.path.getmtime(path) + 5,) * 2)

    def boom(*_a, **_k):
        raise RuntimeError("canceling statement due to statement timeout")

    monkeypatch.setattr(convo_miner, "assert_no_collisions", boom)
    with pytest.raises((MineFileErrors, RuntimeError)):
        convo_miner.mine_convos(str(convos), palace, wing="w")
    assert not any(SECRET in d for d in _docs(palace, "mempalace_drawers")), (
        "sensitive text left in shared"
    )
    assert any(SECRET in d for d in _docs(palace, "mempalace_private_drawers")), (
        "the orphan's own text was lost"
    )
