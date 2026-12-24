"""A resumed mine parse peaks at about 2x its transcript, user-heavy text included, plus O(tail).

The incremental read parses only the bytes after its checkpoint, yet
a resumed mine held a whole-transcript-sized state on top of the transcript it
returns: the checkpoint stored every message's text, the resume loaded all of it
back (the decompressed record and the parsed one at once), re-joined it into the
transcript, and the save serialised all of it again. Measured on a lane host: the
parse phase rose ~77 MiB for a 20 MB transcript and ~190 MiB for 50 MB, resumed or not.

These tests hold a resumed read over a transcript with a large old part and a small
tail to:

* the transcript a full read gives (the contract of jsonl_checkpoint);
* a peak (tracemalloc, Python allocations) within twice the memory of the transcript
  it returns plus an allowance per tail byte: the returned string itself is O(file),
  and so is the stored text it is joined from, held once; anything else is O(tail).
  The memory, not the length: a transcript with any character past U+00FF (the
  "→" of a tool result) is two bytes a character in CPython;
* a fold that never holds more messages than the open turn plus the tail's;
* user turns spellchecked at read time, under the speller in force then (the
  speller reads the entity registry's known names, which change between mines).

Fixtures are fake sessions built at run time.
"""

import gc
import json
import os
import sys
import tracemalloc

import pytest

from mempalace import jsonl_checkpoint as jc
from mempalace import normalize as nz
from mempalace import spellcheck
from mempalace.normalize import normalize_conversations

OLD_TURNS = 400
TAIL_TURNS = 4
WORDS = 2000  # words of assistant text per turn: ~20 KB, so the old part is ~8 MB


def _line(obj) -> bytes:
    return json.dumps(obj).encode("utf-8") + b"\n"


def _turns(tag: str, start: int, n: int) -> bytes:
    """n exchanges: a question, an assistant turn with text and a tool_use, the
    tool_result (merged into the assistant turn), and a short answer."""
    out = []
    for i in range(start, start + n):
        tid = f"toolu_{tag}_{i}"
        text = " ".join(f"{tag}{i}w{k}" for k in range(WORDS))
        out.append(
            _line({"type": "user", "message": {"content": f"question {i} about the {tag} build"}})
        )
        out.append(
            _line(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "text", "text": text},
                            {
                                "type": "tool_use",
                                "id": tid,
                                "name": "Bash",
                                "input": {"command": "ls"},
                            },
                        ]
                    },
                }
            )
        )
        out.append(
            _line(
                {
                    "type": "user",
                    "message": {
                        "content": [
                            {"type": "tool_result", "tool_use_id": tid, "content": f"ok {i}"}
                        ]
                    },
                }
            )
        )
        out.append(_line({"type": "assistant", "message": {"content": f"answer {i} for {tag}"}}))
    return b"".join(out)


@pytest.fixture
def cp_dir(tmp_path, monkeypatch):
    d = tmp_path / "checkpoints"
    monkeypatch.setenv("MEMPALACE_MINE_CHECKPOINT_DIR", str(d))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 0)
    return d


@pytest.fixture
def no_speller(monkeypatch):
    """The same transcript on every host: the speller passes text through."""
    monkeypatch.setattr(spellcheck, "spellcheck_user_text", lambda text, known_names=None: text)


@pytest.fixture
def grown(tmp_path, cp_dir, no_speller):
    """A transcript mined once (its checkpoint written), then grown by a small tail."""
    path = tmp_path / "session.jsonl"
    path.write_bytes(_turns("old", 0, OLD_TURNS))
    assert jc.read_claude_code_jsonl(str(path)) is not None
    tail = _turns("new", OLD_TURNS, TAIL_TURNS)
    with open(path, "ab") as f:
        f.write(tail)
    return path, len(tail)


@pytest.fixture
def fed(monkeypatch):
    """Count the raw bytes the incremental reader parses (the resume is real)."""
    counter = {"bytes": 0}
    inner = jc._feed_line

    def counting(fold, tsfold, raw, at_start):
        counter["bytes"] += len(raw)
        return inner(fold, tsfold, raw, at_start)

    monkeypatch.setattr(jc, "_feed_line", counting)
    return counter


def test_a_resumed_read_holds_o_tail_beyond_its_transcript(grown, fed):
    path, tail_bytes = grown
    gc.collect()
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        transcript, _ = jc.read_claude_code_jsonl(str(path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert fed["bytes"] == tail_bytes, "the read did not resume from the checkpoint"
    assert transcript == normalize_conversations(str(path))[0]
    size = sys.getsizeof(transcript)
    bound = 2 * size + 64 * tail_bytes + (1 << 20)
    assert peak <= bound, (
        f"peak {peak / 2**20:.1f} MiB for a {size / 2**20:.1f} MiB transcript "
        f"and a {tail_bytes / 2**10:.0f} KiB tail (bound {bound / 2**20:.1f} MiB)"
    )


def test_a_resumed_fold_holds_only_the_open_turn_and_the_tail(grown, monkeypatch):
    path, _ = grown
    most = {"n": 0}
    feed = nz._ClaudeCodeFold.feed

    def counting(self, line):
        feed(self, line)
        most["n"] = max(most["n"], len(self.messages))

    monkeypatch.setattr(nz._ClaudeCodeFold, "feed", counting)
    transcript, _ = jc.read_claude_code_jsonl(str(path))
    assert transcript is not None
    # each turn is one user and one assistant message; the open turn is at most two more
    assert most["n"] <= 2 * TAIL_TURNS + 2, f"the resumed fold held {most['n']} messages"


def test_user_turns_are_spellchecked_by_the_speller_in_force(grown, monkeypatch):
    """A resume renders old user turns with the speller of this read, not the one of
    the read that wrote the checkpoint (known names change between mines)."""
    path, _ = grown
    monkeypatch.setattr(
        spellcheck,
        "spellcheck_user_text",
        lambda text, known_names=None: text.replace("question", "Q"),
    )
    transcript, _ = jc.read_claude_code_jsonl(str(path))
    assert transcript == normalize_conversations(str(path))[0]
    assert "> Q 0 about the old build" in transcript


@pytest.mark.parametrize("seed", range(40))
def test_pieces_render_the_transcript_whole_and_split_at_the_last_block(seed):
    """_transcript_pieces + _render_pieces give _messages_to_transcript, and so do
    the closed blocks' pieces (last=False) followed by the last block's."""
    import random

    rnd = random.Random(seed)
    messages = [
        (rnd.choice(("user", "assistant")), f"t{i}" + "x" * rnd.randrange(3))
        for i in range(rnd.randrange(9))
    ]
    want = nz._messages_to_transcript(messages, spellcheck=False)
    assert nz._render_pieces(nz._transcript_pieces(messages), spellcheck=False) == want
    cut = nz._final_block_start(messages)
    split = nz._transcript_pieces(messages[:cut], last=False) + nz._transcript_pieces(
        messages[cut:]
    )
    assert nz._render_pieces(split, spellcheck=False) == want


def test_a_lone_surrogate_survives_a_resume(tmp_path, cp_dir, no_speller):
    """JSON can carry a lone surrogate ("\\ud800"); the stored pieces keep it."""
    path = tmp_path / "s.jsonl"
    odd = _line({"type": "assistant", "message": {"content": "half a pair: \ud800 here"}})
    path.write_bytes(_turns("a", 0, 3) + odd + _turns("b", 3, 2))
    assert jc.read_claude_code_jsonl(str(path)) is not None
    with open(path, "ab") as f:
        f.write(_turns("c", 5, 2))
    got, _ = jc.read_claude_code_jsonl(str(path))
    assert "\ud800" in got
    assert got == normalize_conversations(str(path))[0]


def _user_heavy_turns(tag: str, start: int, n: int) -> bytes:
    """n exchanges whose text is all in the user turn: a long question, a short answer."""
    out = []
    for i in range(start, start + n):
        text = " ".join(f"{tag}{i}q{k}" for k in range(WORDS))
        out.append(_line({"type": "user", "message": {"content": text}}))
        out.append(_line({"type": "assistant", "message": {"content": f"answer {i} for {tag}"}}))
    return b"".join(out)


@pytest.fixture
def grown_user_heavy(tmp_path, cp_dir, no_speller):
    path = tmp_path / "session.jsonl"
    path.write_bytes(_user_heavy_turns("old", 0, OLD_TURNS))
    assert jc.read_claude_code_jsonl(str(path)) is not None
    tail = _user_heavy_turns("new", OLD_TURNS, TAIL_TURNS)
    with open(path, "ab") as f:
        f.write(tail)
    return path, len(tail)


def test_a_resumed_read_of_user_heavy_text_holds_about_two_transcripts(grown_user_heavy, fed):
    """User text is stored raw and rendered at read time. A read that kept the stored pieces while it
    rendered and joined them held three transcripts at once for text that is mostly user turns (3.02x
    measured, mempalace#759); each stored piece is dropped once rendered, so the bound is the same 2x as
    for assistant-heavy text."""
    path, tail_bytes = grown_user_heavy
    gc.collect()
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        transcript, _ = jc.read_claude_code_jsonl(str(path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert fed["bytes"] == tail_bytes, "the read did not resume from the checkpoint"
    assert transcript == normalize_conversations(str(path))[0]
    size = sys.getsizeof(transcript)
    print(f"user-heavy peak/size = {peak / size:.2f}")
    bound = 2 * size + 4 * tail_bytes + (1 << 20)
    assert peak <= bound, (
        f"peak {peak / 2**20:.1f} MiB for a {size / 2**20:.1f} MiB transcript "
        f"and a {tail_bytes / 2**10:.0f} KiB tail (bound {bound / 2**20:.1f} MiB)"
    )


def test_draining_render_equals_render_and_empties_its_list():
    """The renderer the resume uses gives the same text and leaves no piece behind."""
    pieces = [("a", "one\n"), ("u", "a question"), ("a", "two\n"), ("u", "another")]
    want = nz._render_pieces(list(pieces), spellcheck=False)
    work = list(pieces)
    assert nz._render_pieces_draining(work, spellcheck=False) == want
    assert work == []


def test_a_second_resume_after_the_second_pass_save_gives_the_full_read(grown_user_heavy, fed):
    """The save after a resume takes the stored pieces in a second pass from the checkpoint: the
    checkpoint it writes resumes again to the transcript a full read gives."""
    path, tail_bytes = grown_user_heavy
    jc.read_claude_code_jsonl(str(path))  # resumes, then saves through the second pass
    assert fed["bytes"] == tail_bytes
    more = _user_heavy_turns("more", OLD_TURNS + TAIL_TURNS, 2)
    with open(path, "ab") as f:
        f.write(more)
    fed["bytes"] = 0
    got, _ = jc.read_claude_code_jsonl(str(path))
    assert fed["bytes"] == len(more), "the second-pass checkpoint did not resume"
    assert got == normalize_conversations(str(path))[0]


def test_no_save_when_the_stored_pieces_cannot_be_read_again(
    grown_user_heavy, fed, monkeypatch, caplog
):
    """A second pass that finds no checkpoint (not expected under the lock) saves nothing rather than a
    checkpoint without its stored text: the transcript is still whole, and the next read starts from
    the old checkpoint."""
    path, tail_bytes = grown_user_heavy
    inner = jc._load
    calls = {"n": 0}

    def first_only(*a, **k):
        calls["n"] += 1
        return inner(*a, **k) if calls["n"] == 1 else None

    monkeypatch.setattr(jc, "_load", first_only)
    ckpt = jc.checkpoint_path(str(path), False)
    before = open(ckpt, "rb").read()
    with caplog.at_level("WARNING", logger=jc.logger.name):
        got, _ = jc.read_claude_code_jsonl(str(path))
    assert calls["n"] == 2
    assert got == normalize_conversations(str(path))[0]
    assert "could not be read again" in caplog.text
    assert open(ckpt, "rb").read() == before, "a checkpoint was written without the second pass"


@pytest.mark.parametrize("where", ["open", "read"])
def test_an_io_error_inside_the_second_pass_keeps_the_old_checkpoint(
    grown_user_heavy, fed, monkeypatch, caplog, where
):
    """An I/O error inside the second pass's own load (not a stand-in for _load) leaves the old
    checkpoint in place: the first pass's cleanup of a bad checkpoint does not apply to the second,
    so the next read still resumes (CodeRabbit on #779, comment 5020350763)."""
    path, tail_bytes = grown_user_heavy
    ckpt = jc.checkpoint_path(str(path), False)
    before = open(ckpt, "rb").read()
    name = os.path.basename(ckpt)
    calls = {"n": 0}
    if where == "open":
        inner = jc._open_private_file

        def flaky(dfd, n):
            if n == name:
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError(5, "injected EIO on the second open")
            return inner(dfd, n)

        monkeypatch.setattr(jc, "_open_private_file", flaky)
    else:
        inner = jc._read_record

        def flaky(*a, **k):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(5, "injected EIO on the second read")
            return inner(*a, **k)

        monkeypatch.setattr(jc, "_read_record", flaky)
    with caplog.at_level("WARNING", logger=jc.logger.name):
        got, _ = jc.read_claude_code_jsonl(str(path))
    assert calls["n"] == 2, "the error was not injected into the second pass"
    assert got == normalize_conversations(str(path))[0]
    assert "could not be read again" in caplog.text
    assert os.path.exists(ckpt), "the second pass deleted the old checkpoint"
    assert open(ckpt, "rb").read() == before


def test_a_bounded_read_whose_stored_pieces_cannot_be_read_again_returns_the_whole_transcript(
    grown_user_heavy, fed, monkeypatch, caplog
):
    """The same failure on a bounded read (#781): the piece cut early saved nothing, so read_bounded reads
    again without the bound and returns the whole transcript, not the cut piece (xreview #779 r1 item 2)."""
    path, tail_bytes = grown_user_heavy
    inner = jc._load
    calls = {"n": 0}

    def first_only(*a, **k):
        calls["n"] += 1
        return inner(*a, **k) if calls["n"] == 1 else None

    monkeypatch.setattr(jc, "_load", first_only)
    with caplog.at_level("WARNING", logger=jc.logger.name):
        (got, _), partial = jc.read_bounded(str(path), max_new_bytes=max(1, tail_bytes // 3))
    assert "could not be read again" in caplog.text
    assert partial is False
    assert got == normalize_conversations(str(path))[0]
