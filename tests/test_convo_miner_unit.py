"""Unit tests for convo_miner pure functions (no chromadb needed)."""

import contextlib
import sys

import pytest

from mempalace.convo_miner import (
    CHUNK_SIZE,
    _emit_bounded,
    _extract_authored_at,
    _file_chunks_locked,
    _source_file_delete_ids,
    chunk_exchanges,
    detect_convo_room,
    scan_convos,
)


class TestChunkExchanges:
    def test_exchange_chunking(self):
        content = (
            "> What is memory?\n"
            "Memory is persistence of information over time.\n\n"
            "> Why does it matter?\n"
            "It enables continuity across sessions and conversations.\n\n"
            "> How do we build it?\n"
            "With structured storage and retrieval mechanisms.\n"
        )
        chunks = chunk_exchanges(content)
        assert len(chunks) >= 2
        assert all("content" in c and "chunk_index" in c for c in chunks)

    def test_paragraph_fallback(self):
        """Content without '>' lines falls back to paragraph chunking."""
        content = (
            "This is a long paragraph about memory systems. " * 10 + "\n\n"
            "This is another paragraph about storage. " * 10 + "\n\n"
            "And a third paragraph about retrieval. " * 10
        )
        chunks = chunk_exchanges(content)
        assert len(chunks) >= 2

    def test_paragraph_line_group_fallback(self):
        """Long content with no paragraph breaks chunks by line groups.

        Each emitted drawer must respect CHUNK_SIZE. Before #1534 the
        fallback chunker emitted one drawer per 25-line group without
        a size cap, so a 25-line group of long lines produced an
        oversized drawer that crashed embedding upsert.
        """
        lines = [f"Line {i}: some content that is meaningful" for i in range(60)]
        content = "\n".join(lines)
        chunks = chunk_exchanges(content)
        assert len(chunks) >= 1
        max_len = max(len(c["content"]) for c in chunks)
        assert max_len <= CHUNK_SIZE, f"oversized chunk: max_len={max_len}"

    def test_line_group_fallback_attaches_sub_min_trailing_group(self):
        """A trailing line-group at or below MIN_CHUNK_SIZE is kept by
        attaching it to the previous drawer, not emitted as a tiny drawer
        and not dropped."""
        lines = [f"Line {i}" for i in range(51)]
        content = "\n".join(lines)
        chunks = chunk_exchanges(content)

        assert len(chunks) == 2, f"expected groups 0-24 and 25-50; got {len(chunks)}"
        assert chunks[1]["content"].endswith("Line 49\nLine 50")

    def test_empty_content(self):
        chunks = chunk_exchanges("")
        assert chunks == []

    def test_short_content_kept(self):
        """Content below MIN_CHUNK_SIZE is still filed verbatim."""
        chunks = chunk_exchanges("> hi\nbye")
        assert [c["content"] for c in chunks] == ["> hi\nbye"]

    def test_response_after_horizontal_rule_kept(self):
        """A ``---`` rule inside an AI response is part of the response.
        It used to end the response and drop everything up to the next turn."""
        content = (
            "> how do we release?\n"
            "Phase one: freeze the branch.\n\n---\n\n"
            "Phase two: tag and publish the wheel.\n\n"
            "> and the rollback?\n"
            "Yank the release and repoint latest.\n\n"
            "> changelog?\n"
            "Curate it by theme.\n"
        )
        chunks = chunk_exchanges(content)
        assert chunks[0]["content"] == (
            "> how do we release?\n"
            "Phase one: freeze the branch.\n\n---\n\n"
            "Phase two: tag and publish the wheel."
        )

    def test_text_before_first_turn_kept(self):
        """Text before the first user turn is filed as its own unit."""
        content = (
            "Session notes written before the conversation started.\n\n"
            "> first question here?\nFirst answer with some detail.\n"
            "> second question here?\nSecond answer with some detail.\n"
            "> third question here?\nThird answer with some detail.\n"
        )
        chunks = chunk_exchanges(content)
        assert chunks[0]["content"] == "Session notes written before the conversation started."
        assert chunks[1]["content"].startswith("> first question here?")

    def test_tiny_exchange_attached_to_previous(self):
        """An exchange at or below MIN_CHUNK_SIZE joins the previous drawer."""
        content = (
            "> what should we name the module?\nCall it palace_graph, it maps rooms.\n"
            "> ok\n"
            "> and the tests?\nMirror the module name under tests/ as usual.\n"
        )
        chunks = chunk_exchanges(content)
        assert len(chunks) == 2
        assert chunks[0]["content"].endswith("it maps rooms.\n> ok")
        assert chunks[1]["content"].startswith("> and the tests?")

    def test_tiny_exchange_keeps_the_blank_line_before_it(self):
        """Joining a small unit to the previous drawer keeps the separator that
        stood between them in the source, not a single newline."""
        content = (
            "> what should we name the module?\nCall it palace_graph, it maps rooms.\n\n"
            "> ok\n"
            "> and the tests?\nMirror the module name under tests/ as usual.\n"
        )
        chunks = chunk_exchanges(content)
        assert chunks[0]["content"].endswith("it maps rooms.\n\n> ok")

    def test_every_word_survives(self):
        """No input word is lost across exchange, preamble, rule, and tiny units."""
        content = (
            "alpha preamble words\n\n"
            "> bravo question?\ncharlie answer\n\n---\n\ndelta after rule\n"
            "> ok\n"
            "> echo question?\n" + "foxtrot " * 150 + "\n"
        )
        stored = " ".join(c["content"] for c in chunk_exchanges(content)).split()
        for word in content.split():
            assert word in stored, word

    def test_oversized_exchange_split_at_whitespace(self):
        """Splitting an oversized exchange never cuts a word in two."""
        content = "> q?\n" + "wordy " * 300 + "\n> q2?\nanswer text here\n> q3?\nanswer text\n"
        chunks = chunk_exchanges(content)
        assert sum("wordy" in c["content"] for c in chunks) > 1
        input_words = set(content.split())
        for chunk in chunks:
            assert len(chunk["content"]) <= CHUNK_SIZE
            assert set(chunk["content"].split()) <= input_words

    def test_chunk_size_zero_raises_valueerror(self):
        """Reject chunk_size == 0 explicitly.

        Without this guard, `_chunk_by_exchange` enters an infinite loop:
        content[:0] is empty, content[0:] is the whole string, and the
        remainder never shrinks.
        """
        content = (
            "> What is memory?\nMemory is persistence.\n\n" * 4  # force the split branch
        )
        with pytest.raises(ValueError, match="chunk_size must be > 0"):
            chunk_exchanges(content, chunk_size=0)

    def test_chunk_size_negative_raises_valueerror(self):
        """Reject chunk_size < 0. Negative slicing would also loop forever
        (content[:-1] → all but last, remainder[-1:] → last char repeated)."""
        content = "> hi\nsome response text here that is long enough to chunk\n\n" * 4
        with pytest.raises(ValueError, match="chunk_size must be > 0"):
            chunk_exchanges(content, chunk_size=-10)

    def test_min_chunk_size_negative_raises_valueerror(self):
        """Reject min_chunk_size < 0. A negative threshold silently
        breaks the `if len(part.strip()) > min_chunk_size` gate — every
        chunk including empty ones gets appended."""
        with pytest.raises(ValueError, match="min_chunk_size must be >= 0"):
            chunk_exchanges("> hi\nbye", min_chunk_size=-1)

    def test_min_chunk_size_zero_allowed(self):
        """min_chunk_size == 0 is legal — means 'accept any non-empty chunk'."""
        content = "> What is memory?\nMemory is persistence of information.\n" * 3
        chunks = chunk_exchanges(content, min_chunk_size=0)
        assert isinstance(chunks, list)

    def test_long_ai_response_not_truncated(self):
        """AI responses longer than 8 lines must be stored in full (verbatim principle)."""
        lines = [f"Step {i}: important detail that must be stored" for i in range(1, 14)]
        content = "> How do I implement authentication?\n" + "\n".join(lines)
        chunks = chunk_exchanges(content)
        assert len(chunks) >= 1
        stored = chunks[0]["content"]
        # All 13 lines must be present — none silently dropped
        for i in range(1, 14):
            assert f"Step {i}:" in stored, f"Step {i} was truncated and not stored"

    def test_paragraph_loop_enforces_chunk_size(self):
        """A paragraph longer than CHUNK_SIZE must split into multiple
        bounded drawers. Regression for #1534: the paragraph loop in
        ``_chunk_by_paragraph`` used to append each paragraph as a
        single drawer regardless of size, producing one giant chunk
        that crashed embedding upsert with
        ``RuntimeError: Invalid buffer size: ... GiB``.
        """
        big_para = "x" * 5000
        tail = "small paragraph tail of meaningful length"
        content = big_para + "\n\n" + tail
        chunks = chunk_exchanges(content)
        max_len = max(len(c["content"]) for c in chunks)
        assert max_len <= CHUNK_SIZE, f"oversized chunk: max_len={max_len}"
        assert len(chunks) > 1, "5000-char content should produce multiple drawers"
        assert chunks[-1]["content"] == tail, (
            "trailing paragraph must be preserved as the last drawer"
        )

    def test_custom_chunk_size_propagates_to_paragraph_path(self):
        """User-supplied chunk_size must govern the paragraph chunker, not
        only the exchange chunker. Confirms config plumbing reaches both
        paths after the #1534 fix.
        """
        big_para = "y" * 3000
        content = big_para + "\n\ntail paragraph of meaningful length"
        chunks = chunk_exchanges(content, chunk_size=400)
        max_len = max(len(c["content"]) for c in chunks)
        assert max_len <= 400, f"oversized chunk under custom chunk_size=400: {max_len}"

    def test_paragraph_gaps_and_indentation_are_the_sources_own(self):
        """A short paragraph joins the drawer before it with the text that stood between them, and a drawer that
        starts at a paragraph keeps that line's indentation."""
        long = "a paragraph long enough to be a drawer of its own"
        content = f"{long}  \n\n\n\n    - one\n \t\n\n- two\n\n        code({long})  \n\n\n"
        chunks = [c["content"] for c in chunk_exchanges(content)]
        assert chunks == [
            f"{long}  \n\n\n\n    - one\n \t\n\n- two",
            f"        code({long})  ",
        ]

    def test_line_groups_keep_the_lines_between_them(self):
        """No blank-line break in a long text: groups of lines. The blank-looking line at a group's edge stays when
        the next group joins, and so does its first line's indentation."""
        lines = [f"line {i} of the log" for i in range(24)] + ["  "] + ["    x"]
        assert [c["content"] for c in chunk_exchanges("\n".join(lines))] == ["\n".join(lines)]

    def test_paragraphs_with_the_usual_break_chunk_as_before(self):
        """Breaks of one blank line and no indentation: byte for byte the drawers filed before, so nothing re-files."""
        paras = [f"paragraph {i} " + "w" * (1 + i * 37 % 90) for i in range(60)]
        assert [c["content"] for c in chunk_exchanges("\n\n".join(paras) + "\n")] == _old_chunks(
            paras
        )

    def test_paragraph_loop_no_content_loss(self):
        """Verbatim principle: every char of a single long paragraph lands
        in some drawer in order. The slicing helper must not drop or
        reorder content."""
        content = "a" * 5000
        chunks = chunk_exchanges(content)
        joined = "".join(c["content"] for c in chunks)
        assert joined == content

    def test_chunk_exactly_at_size_boundary(self):
        """Content length == CHUNK_SIZE produces exactly one drawer of CHUNK_SIZE."""
        content = "z" * CHUNK_SIZE
        chunks = chunk_exchanges(content)
        assert len(chunks) == 1
        assert len(chunks[0]["content"]) == CHUNK_SIZE

    def test_chunk_many_multiples_of_size(self):
        """Content length == 8 * CHUNK_SIZE produces exactly 8 drawers, each
        of length CHUNK_SIZE."""
        content = "w" * (8 * CHUNK_SIZE)
        chunks = chunk_exchanges(content)
        assert len(chunks) == 8
        assert all(len(c["content"]) == CHUNK_SIZE for c in chunks)

    def test_paragraph_loop_preserves_slice_order(self):
        """Slices must appear in source order. Guards against a future
        regression where the helper reverses, shuffles, or duplicates
        slices — the verbatim invariant in CLAUDE.md depends on order
        as well as content."""
        content = "a" * CHUNK_SIZE + "b" * CHUNK_SIZE + "c" * CHUNK_SIZE
        chunks = chunk_exchanges(content)
        assert len(chunks) == 3
        assert chunks[0]["content"] == "a" * CHUNK_SIZE
        assert chunks[1]["content"] == "b" * CHUNK_SIZE
        assert chunks[2]["content"] == "c" * CHUNK_SIZE

    def test_ai_response_preserves_blank_lines(self):
        """Blank lines inside an AI response must survive ingestion (verbatim principle).

        A response with paragraph breaks separates distinct ideas; collapsing the
        blank lines loses that boundary and fuses unrelated content.
        """
        # Three `>` turns route through _chunk_by_exchange (the exchange-pair path).
        content = (
            "> explain the architecture\n"
            "First paragraph introducing the system.\n"
            "\n"
            "Second paragraph about the data layer.\n"
            "\n"
            "Third paragraph about retrieval.\n"
            "\n"
            "> what about caching?\n"
            "Cache lives in memory and is invalidated on write.\n"
            "\n"
            "> and persistence?\n"
            "Persistence lives on disk via SQLite and Chroma.\n"
        )
        chunks = chunk_exchanges(content)
        assert len(chunks) >= 1
        stored = "\n".join(c["content"] for c in chunks)
        # Paragraph break between the three bodies must survive as `\n\n`.
        assert "First paragraph introducing the system.\n\nSecond paragraph" in stored
        assert "Second paragraph about the data layer.\n\nThird paragraph" in stored

    def test_ai_response_preserves_line_structure(self):
        """Line-oriented content (lists, code fences, tables) must keep newlines.

        Joining lines with a single space fuses structurally distinct tokens,
        breaks downstream search, and destroys code blocks.
        """
        content = (
            "> show me the steps\n"
            "1. First step\n"
            "2. Second step\n"
            "3. Third step\n"
            "```python\n"
            "def hello():\n"
            "    return 'world'\n"
            "```\n"
            "\n"
            "> what next?\n"
            "Run the test suite.\n"
            "\n"
            "> anything else?\n"
            "Ship the feature.\n"
        )
        chunks = chunk_exchanges(content)
        assert len(chunks) >= 1
        stored = "\n".join(c["content"] for c in chunks)
        # Each list item keeps its own line (not "1. First step 2. Second step").
        assert "1. First step\n2. Second step\n3. Third step" in stored
        # Code fence survives intact, with indentation preserved.
        assert "```python\ndef hello():\n    return 'world'\n```" in stored


class TestEmitBounded:
    """Direct unit tests for the chunk-size-enforcement helper."""

    def test_emits_no_oversized_chunks(self):
        chunks = []
        _emit_bounded(chunks, "abc" * 20, chunk_size=10, min_chunk_size=0)
        assert all(len(c["content"]) <= 10 for c in chunks)

    def test_assigns_sequential_chunk_indices(self):
        chunks = []
        _emit_bounded(chunks, "x" * 25, chunk_size=10, min_chunk_size=0)
        assert [c["chunk_index"] for c in chunks] == [0, 1, 2]

    def test_continues_existing_chunk_index(self):
        chunks = [{"content": "pre-existing entry", "chunk_index": 0}]
        _emit_bounded(chunks, "y" * 5, chunk_size=10, min_chunk_size=0)
        assert len(chunks) == 2
        assert chunks[1]["chunk_index"] == 1

    def test_empty_content_noop(self):
        chunks = []
        _emit_bounded(chunks, "", chunk_size=10, min_chunk_size=0)
        assert chunks == []

    def test_small_trailing_slice_preserved(self):
        """Once the whole content passes the floor, every slice is emitted
        verbatim so small trailing remainders are not silently dropped.
        Regression test for the data-loss class flagged on PR #1538."""
        chunks = []
        _emit_bounded(chunks, "z" * 23, chunk_size=10, min_chunk_size=5)
        assert len(chunks) == 3
        assert [len(c["content"]) for c in chunks] == [10, 10, 3]
        assert "".join(c["content"] for c in chunks) == "z" * 23

    def test_trailing_whitespace_slice_preserved_when_whole_passes(self):
        """When the whole content passes the floor, a trailing
        whitespace-only slice is preserved verbatim rather than dropped.
        The floor is a noise filter on the WHOLE input, not a per-slice gate."""
        chunks = []
        _emit_bounded(chunks, "a" * 10 + " " * 10, chunk_size=10, min_chunk_size=5)
        assert len(chunks) == 2
        assert chunks[0]["content"] == "a" * 10
        assert chunks[1]["content"] == " " * 10

    def test_whitespace_only_content_dropped(self):
        """Whitespace-only input carries no text and produces no drawer."""
        chunks = []
        _emit_bounded(chunks, " " * 100, chunk_size=10, min_chunk_size=5)
        assert chunks == []

    def test_below_floor_content_kept_on_its_own_without_a_previous_drawer(self):
        chunks = []
        _emit_bounded(chunks, "ab", chunk_size=10, min_chunk_size=5)
        assert chunks == [{"content": "ab", "chunk_index": 0}]

    def test_below_floor_content_attached_with_joiner(self):
        chunks = [{"content": "first", "chunk_index": 0}]
        _emit_bounded(chunks, "ab", chunk_size=10, min_chunk_size=5, joiner="\n\n")
        assert chunks == [{"content": "first\n\nab", "chunk_index": 0}]

    def test_below_floor_content_emitted_alone_when_previous_is_full(self):
        chunks = [{"content": "x" * 9, "chunk_index": 0}]
        _emit_bounded(chunks, "ab", chunk_size=10, min_chunk_size=5)
        assert [c["content"] for c in chunks] == ["x" * 9, "ab"]
        assert chunks[1]["chunk_index"] == 1

    def test_split_prefers_whitespace_in_back_half(self):
        chunks = []
        _emit_bounded(chunks, "aaaaaa bbbb cc", chunk_size=10, min_chunk_size=0)
        assert [c["content"] for c in chunks] == ["aaaaaa ", "bbbb cc"]

    def test_split_ignores_whitespace_in_front_half(self):
        """A cut that early would halve the drawer; cut at chunk_size instead."""
        chunks = []
        _emit_bounded(chunks, "ab " + "c" * 20, chunk_size=10, min_chunk_size=0)
        assert [c["content"] for c in chunks] == ["ab ccccccc", "c" * 10, "ccc"]

    def test_split_805_chars_at_chunk_size_800_preserves_tail(self):
        """805 chars at chunk_size=800 produces a 5-char tail. With the
        whole-content floor (not per-slice), the 5-char tail is preserved
        verbatim. Directly addresses the data-loss scenario raised on PR #1538."""
        chunks = []
        _emit_bounded(chunks, "y" * 805, chunk_size=800, min_chunk_size=30)
        assert len(chunks) == 2
        assert chunks[0]["content"] == "y" * 800
        assert chunks[1]["content"] == "y" * 5
        assert "".join(c["content"] for c in chunks) == "y" * 805


class TestDetectConvoRoom:
    # Tests updated 2026-05-14 (hybrid-search-taxonomy spec): detect_convo_room
    # now emits only canonical rooms. 'technical' and 'general' were dropped
    # in favor of 'references' (code/data) + 'problems' (bug/error) and
    # 'discoveries' (catch-all). See familiar.realm.watch hybrid-search spec
    # for the full taxonomy.

    def test_bug_content_routes_to_problems(self):
        # 'bug', 'error', 'debug', 'fix' all map to problems
        content = "Let me debug this python function and fix the code error in the api"
        assert detect_convo_room(content) == "problems"

    def test_code_content_routes_to_references(self):
        # Code/data content without bug keywords lands in references
        content = "The api uses a python function over the database server with git deploy"
        assert detect_convo_room(content) == "references"

    def test_planning_room(self):
        content = "We need to plan the roadmap for the next sprint and set milestone deadlines"
        assert detect_convo_room(content) == "planning"

    def test_architecture_room(self):
        content = "The architecture uses a service layer with component interface and module design"
        assert detect_convo_room(content) == "architecture"

    def test_decisions_room(self):
        content = "We decided to switch and migrated to the new framework after we chose it"
        assert detect_convo_room(content) == "decisions"

    def test_unmatched_content_falls_back_to_discoveries(self):
        # Per spec, 'discoveries' is the canonical catch-all (replacing
        # the legacy 'general' fallback).
        content = "Hello, how are you doing today? The weather is nice."
        assert detect_convo_room(content) == "discoveries"

    def test_sessions_room(self):
        # New canonical room — diary/checkpoint/conversation flavored content
        content = "This conversation is a checkpoint of our chat session about the diary."
        assert detect_convo_room(content) == "sessions"


class TestScanConvos:
    def test_scan_finds_txt_and_md(self, tmp_path):
        (tmp_path / "chat.txt").write_text("hello", encoding="utf-8")
        (tmp_path / "notes.md").write_text("world", encoding="utf-8")
        (tmp_path / "image.png").write_bytes(b"fake")
        files = scan_convos(str(tmp_path))
        extensions = {f.suffix for f in files}
        assert ".txt" in extensions
        assert ".md" in extensions
        assert ".png" not in extensions

    def test_scan_skips_git_dir(self, tmp_path):
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config.txt").write_text("git stuff", encoding="utf-8")
        (tmp_path / "chat.txt").write_text("hello", encoding="utf-8")
        files = scan_convos(str(tmp_path))
        assert len(files) == 1

    def test_scan_skips_meta_json(self, tmp_path):
        (tmp_path / "chat.meta.json").write_text("{}", encoding="utf-8")
        (tmp_path / "chat.json").write_text("{}", encoding="utf-8")
        files = scan_convos(str(tmp_path))
        names = [f.name for f in files]
        assert "chat.json" in names
        assert "chat.meta.json" not in names

    def test_scan_empty_dir(self, tmp_path):
        files = scan_convos(str(tmp_path))
        assert files == []

    def test_scan_skips_tool_results_dirs(self, tmp_path):
        # Claude Code pages large tool outputs to <session>/tool-results/*.txt
        # inside ~/.claude/projects/<slug>/. These are raw machine dumps
        # referenced from the transcript JSONL, not conversations — mining
        # them floods the palace (12.8k drawers measured in the field, one
        # single file produced 3.6k). The scanner must not descend into them.
        session_dir = tmp_path / "1234-5678-session"
        tool_results = session_dir / "tool-results"
        tool_results.mkdir(parents=True)
        (tool_results / "bipc8jdx0.txt").write_text("raw tool dump " * 100, encoding="utf-8")
        (tmp_path / "session.jsonl").write_text('{"type": "user"}', encoding="utf-8")
        files = scan_convos(str(tmp_path))
        names = [f.name for f in files]
        assert "session.jsonl" in names
        assert "bipc8jdx0.txt" not in names

    def test_scan_keeps_regular_nested_dirs(self, tmp_path):
        # The tool-results skip must not turn into a blanket nested-dir skip.
        nested = tmp_path / "archive"
        nested.mkdir()
        (nested / "old-chat.md").write_text("> q\na\n> q2\na2\n> q3\na3", encoding="utf-8")
        files = scan_convos(str(tmp_path))
        assert [f.name for f in files] == ["old-chat.md"]

    def test_scan_skips_claude_code_session_artifacts(self, tmp_path):
        # Workflow run state and classifier debug dumps sit beside session JSONL
        # but are not conversations; a user's own "workflows" folder still scans.
        session_dir = tmp_path / "1234-5678-session"
        (session_dir / "workflows").mkdir(parents=True)
        (session_dir / "workflows" / "wf_3af02285-4b0.json").write_text("{}", encoding="utf-8")
        (session_dir / "auto-mode-classifier-error.txt").write_text("dump", encoding="utf-8")
        (tmp_path / "workflows").mkdir()
        (tmp_path / "workflows" / "chat.md").write_text("> q\na\n> q2\na2", encoding="utf-8")
        # a user's own wf_-prefixed files are conversations (xreview r1 on techempower-org/mempalace#706): only Claude
        # Code's run-state shape, wf_<8 hex>-<hex>.json, is skipped
        (tmp_path / "workflows" / "wf_chat.md").write_text("> q\na\n> q2\na2", encoding="utf-8")
        (tmp_path / "workflows" / "wf_notes.json").write_text("{}", encoding="utf-8")
        (tmp_path / "session.jsonl").write_text('{"type": "user"}', encoding="utf-8")
        files = scan_convos(str(tmp_path))
        assert sorted(f.name for f in files) == [
            "chat.md",
            "session.jsonl",
            "wf_chat.md",
            "wf_notes.json",
        ]

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="symlink creation requires elevated privileges on Windows",
    )
    def test_scan_convos_logs_skipped_symlinks(self, tmp_path, capsys):
        real_target = tmp_path / "outside" / "real.jsonl"
        real_target.parent.mkdir()
        real_target.write_text('{"role":"user","content":"hi"}\n', encoding="utf-8")
        link_root = tmp_path / "link_root"
        link_root.mkdir()
        (link_root / "link.jsonl").symlink_to(real_target)
        (link_root / "regular.jsonl").write_text(
            '{"role":"user","content":"hello"}\n', encoding="utf-8"
        )

        files = scan_convos(str(link_root))

        names = {f.name for f in files}
        assert "link.jsonl" not in names
        assert "regular.jsonl" in names
        err = capsys.readouterr().err
        assert err.count("SKIP:") == 1
        assert "  SKIP:" in err
        assert "link.jsonl" in err
        assert "(symlink)" in err

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="symlink creation requires elevated privileges on Windows",
    )
    def test_scan_convos_logs_dangling_symlink(self, tmp_path, capsys):
        real_target = tmp_path / "outside" / "ghost.jsonl"
        real_target.parent.mkdir()
        real_target.touch()
        link_root = tmp_path / "link_root"
        link_root.mkdir()
        (link_root / "dangling.jsonl").symlink_to(real_target)
        real_target.unlink()  # target deleted, link dangles

        files = scan_convos(str(link_root))

        assert files == []
        err = capsys.readouterr().err
        assert err.count("SKIP:") == 1
        assert "dangling.jsonl" in err
        assert "(symlink)" in err

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="symlink creation requires elevated privileges on Windows",
    )
    def test_scan_convos_logs_nested_symlink_with_relative_path(self, tmp_path, capsys):
        real_target = tmp_path / "outside" / "real.jsonl"
        real_target.parent.mkdir()
        real_target.write_text('{"x":1}\n', encoding="utf-8")
        link_root = tmp_path / "link_root"
        subdir = link_root / "deep" / "subdir"
        subdir.mkdir(parents=True)
        (subdir / "nested.jsonl").symlink_to(real_target)

        files = scan_convos(str(link_root))

        assert files == []
        err = capsys.readouterr().err
        # Forward slash even on Windows (as_posix) and full relative path,
        # not just the leaf — proves relative_to(convo_path) over .name.
        assert "deep/subdir/nested.jsonl" in err
        assert "(symlink)" in err

    def test_scan_skips_oversized_files(self, tmp_path, capsys, monkeypatch):
        import re

        import mempalace.convo_miner as convo_mod

        monkeypatch.setattr(convo_mod, "MAX_FILE_SIZE", 100)

        (tmp_path / "small.txt").write_text("hello " * 5, encoding="utf-8")
        (tmp_path / "big.txt").write_text("hello " * 100, encoding="utf-8")

        files = scan_convos(str(tmp_path))
        names = [f.name for f in files]
        assert "small.txt" in names
        assert "big.txt" not in names

        err = capsys.readouterr().err
        # SKIP message goes to stderr, matching the existing
        # `SKIP: <rel> (symlink)` line in the same function.
        assert "SKIP: big.txt" in err
        # Validate the full template so a drop of the MB suffix or a
        # regression to bare-substring output trips the test.
        assert re.search(r"SKIP: big\.txt \(\d+\.\d+ MB\) exceeds \d+ MB limit", err), err

    def test_scan_skips_unreadable_files(self, tmp_path, capsys, monkeypatch):
        from pathlib import Path

        # .txt is in CONVO_EXTENSIONS so it reaches the size-check gate.
        (tmp_path / "readable.txt").write_text("hi", encoding="utf-8")
        unreadable = tmp_path / "unreadable.txt"
        unreadable.write_text("hi", encoding="utf-8")

        real_stat = Path.stat

        def selective_stat(self, *args, **kwargs):
            # On Py 3.10+, Path.is_symlink() routes through lstat ->
            # stat(follow_symlinks=False). Only raise for the follow-symlinks
            # call that the actual size-check makes, otherwise the test
            # never reaches the size-check arm we want to exercise.
            if self.name == "unreadable.txt" and kwargs.get("follow_symlinks", True):
                raise PermissionError(13, "Permission denied", str(self))
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", selective_stat)

        files = scan_convos(str(tmp_path))
        names = [f.name for f in files]
        assert "readable.txt" in names
        assert "unreadable.txt" not in names

        err = capsys.readouterr().err
        assert "SKIP: unreadable.txt" in err
        assert "stat error" in err

    def test_scan_skips_subagent_dirs_by_default(self, tmp_path):
        # Mimic Claude Code layout: ~/.claude/projects/<slug>/<session>/subagents/agent-*.jsonl
        session_dir = tmp_path / "session-abc"
        session_dir.mkdir()
        (session_dir / "main.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")
        subagents_dir = session_dir / "subagents"
        subagents_dir.mkdir()
        (subagents_dir / "agent-abc.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")
        (subagents_dir / "agent-def.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")

        files = scan_convos(str(tmp_path))
        names = [f.name for f in files]

        assert "main.jsonl" in names
        assert "agent-abc.jsonl" not in names
        assert "agent-def.jsonl" not in names

    def test_scan_includes_subagent_dirs_when_opted_in(self, tmp_path):
        session_dir = tmp_path / "session-abc"
        session_dir.mkdir()
        (session_dir / "main.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")
        subagents_dir = session_dir / "subagents"
        subagents_dir.mkdir()
        (subagents_dir / "agent-abc.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")

        files = scan_convos(str(tmp_path), include_subagents=True)
        names = [f.name for f in files]

        assert "main.jsonl" in names
        assert "agent-abc.jsonl" in names

    def test_scan_skips_subagent_dirs_at_any_depth(self, tmp_path):
        # The "subagents" name match is by directory name, not by depth: verify
        # both shallow (top-level) and nested subagents/ get skipped.
        (tmp_path / "subagents").mkdir()
        (tmp_path / "subagents" / "agent-top.jsonl").write_text("{}", encoding="utf-8")
        nested = tmp_path / "session" / "subagents"
        nested.mkdir(parents=True)
        (nested / "agent-deep.jsonl").write_text("{}", encoding="utf-8")
        (tmp_path / "session" / "main.jsonl").write_text("{}", encoding="utf-8")

        files = scan_convos(str(tmp_path))
        names = [f.name for f in files]

        assert "main.jsonl" in names
        assert "agent-top.jsonl" not in names
        assert "agent-deep.jsonl" not in names

    def test_scan_does_not_skip_suffix_named_dirs(self, tmp_path):
        # Exact name match only: 'mysubagents' or 'subagentsbackup' must still
        # be mined. Guards against future regression to substring/regex match.
        for dir_name in ("mysubagents", "subagentsbackup", "subagent"):
            d = tmp_path / dir_name
            d.mkdir()
            (d / f"{dir_name}.jsonl").write_text("{}", encoding="utf-8")

        files = scan_convos(str(tmp_path))
        names = {f.name for f in files}

        assert "mysubagents.jsonl" in names
        assert "subagentsbackup.jsonl" in names
        assert "subagent.jsonl" in names

    def test_scan_skips_subagents_case_insensitive(self, tmp_path):
        # On Windows + macOS APFS the filesystem is case-preserving; if Claude
        # Code or a plugin ever emits 'Subagents' (capitalized), the filter
        # must still match. Only one variant per tmp_path because case-
        # insensitive filesystems collapse 'Subagents' and 'SUBAGENTS'.
        d = tmp_path / "Subagents"
        d.mkdir()
        (d / "agent.jsonl").write_text("{}", encoding="utf-8")
        (tmp_path / "main.jsonl").write_text("{}", encoding="utf-8")

        files = scan_convos(str(tmp_path))
        names = {f.name for f in files}

        assert "main.jsonl" in names
        assert "agent.jsonl" not in names

    def test_scan_mines_an_explicitly_named_file_inside_subagents(self, tmp_path):
        # The skip is directory pruning, so it cannot reach a caller who names
        # one file: that path feeds a single synthetic entry with no directories
        # to prune. The split is deliberate -- --include-subagents governs what a
        # directory walk sweeps up, while naming a path is an explicit request
        # and stays honored. Pinned because the two behaviours were written
        # independently and nothing else exercises them together.
        subagents_dir = tmp_path / "session-abc" / "subagents"
        subagents_dir.mkdir(parents=True)
        target = subagents_dir / "agent-abc.jsonl"
        target.write_text('{"type":"user"}\n', encoding="utf-8")

        files = scan_convos(str(target))

        assert [f.name for f in files] == ["agent-abc.jsonl"]


class TestFileChunksLocked:
    def test_uses_bounded_upsert_batches(self, monkeypatch):
        import mempalace.convo_miner as convo_miner

        class FakeCol:
            def __init__(self):
                self.batch_sizes = []

            def delete(self, *args, **kwargs):
                pass

            def get(self, ids=None, include=None, **kwargs):
                # Pre-mining collision scan probes the collection; empty
                # palace under test, so nothing matches.
                return {"ids": [], "metadatas": []}

            def upsert(self, documents, ids, metadatas):
                self.batch_sizes.append(len(documents))

        chunks = [{"content": f"chunk {i} " * 20, "chunk_index": i} for i in range(5)]
        col = FakeCol()
        monkeypatch.setattr(convo_miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
        monkeypatch.setattr(
            convo_miner, "file_already_mined", lambda collection, source_file, **kwargs: False
        )
        monkeypatch.setattr(convo_miner, "mine_lock", lambda source_file: contextlib.nullcontext())
        monkeypatch.setattr(convo_miner, "_detect_hall_cached", lambda content: "conversations")

        drawers, room_counts, skipped = _file_chunks_locked(
            col, "chat.txt", chunks, "wing", "general", "agent", "exchange"
        )

        assert drawers == 5
        assert dict(room_counts) == {}
        assert skipped is False
        assert col.batch_sizes == [2, 2, 1]

    def test_populates_entities_metadata(self, monkeypatch):
        import mempalace.convo_miner as convo_miner

        class FakeCol:
            def __init__(self):
                self.metas = []

            def delete(self, *args, **kwargs):
                pass

            def get(self, ids=None, include=None, **kwargs):
                return {"ids": [], "metadatas": []}

            def upsert(self, documents, ids, metadatas):
                self.metas.extend(metadatas)

        chunks = [
            {
                "content": "We changed `MemoryStack` in rag/foo.py via do_thing_now().",
                "chunk_index": 0,
            }
        ]
        col = FakeCol()
        monkeypatch.setattr(
            convo_miner, "file_already_mined", lambda collection, source_file, **kwargs: False
        )
        monkeypatch.setattr(convo_miner, "mine_lock", lambda source_file: contextlib.nullcontext())
        monkeypatch.setattr(convo_miner, "_detect_hall_cached", lambda content: "conversations")

        _file_chunks_locked(col, "chat.txt", chunks, "wing", "general", "agent", "exchange")

        entities = col.metas[0]["entities"].split(";")
        assert "MemoryStack" in entities
        assert "rag/foo.py" in entities
        assert "do_thing_now" in entities

    def test_aborts_when_stale_drawer_purge_fails(self, monkeypatch):
        """#105: a failed purge must abort the mine attempt, not silently
        proceed to upsert on top of it — the same swallow already fixed
        for miner.py's process_file at #23, own instance here."""
        import mempalace.convo_miner as convo_miner

        class FailingPurgeCol:
            def __init__(self):
                self.upsert_called = False

            def get(self, *args, **kwargs):
                raise RuntimeError("simulated transient backend error")

            def delete(self, *args, **kwargs):
                pass

            def upsert(self, documents, ids, metadatas):
                self.upsert_called = True

        chunks = [{"content": f"chunk {i} " * 20, "chunk_index": i} for i in range(3)]
        col = FailingPurgeCol()
        monkeypatch.setattr(
            convo_miner, "file_already_mined", lambda collection, source_file, **kwargs: False
        )
        monkeypatch.setattr(convo_miner, "mine_lock", lambda source_file: contextlib.nullcontext())
        monkeypatch.setattr(convo_miner, "_detect_hall_cached", lambda content: "conversations")

        drawers, room_counts, skipped = _file_chunks_locked(
            col, "chat.txt", chunks, "wing", "general", "agent", "exchange"
        )

        assert col.upsert_called is False, (
            "_file_chunks_locked inserted new chunks even though the "
            "stale-drawer purge raised — old and new rows can now coexist "
            "as duplicates/orphans"
        )
        assert drawers == 0
        # A failed purge is an error the mine counts, not an "already filed".
        assert skipped == convo_miner.PURGE_FAILED

    def test_stamps_chunk_total_for_completion_check(self, monkeypatch):
        """Every convo drawer of one pass must carry chunk_total (#2183)."""
        import mempalace.convo_miner as convo_miner

        class FakeCol:
            def __init__(self):
                self.metas = []

            def delete(self, *args, **kwargs):
                pass

            def get(self, ids=None, include=None, **kwargs):
                return {"ids": [], "metadatas": []}

            def upsert(self, documents, ids, metadatas):
                self.metas.extend(metadatas)

        chunks = [{"content": f"chunk {i} " * 20, "chunk_index": i} for i in range(5)]
        col = FakeCol()
        monkeypatch.setattr(convo_miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
        monkeypatch.setattr(
            convo_miner, "file_already_mined", lambda collection, source_file, **kwargs: False
        )
        monkeypatch.setattr(convo_miner, "mine_lock", lambda source_file: contextlib.nullcontext())
        monkeypatch.setattr(convo_miner, "_detect_hall_cached", lambda content: "conversations")

        _file_chunks_locked(col, "chat.txt", chunks, "wing", "general", "agent", "exchange")

        assert len(col.metas) == 5
        assert all(m.get("chunk_total") == 5 for m in col.metas), (
            "not every convo chunk carries the pass's chunk_total — a mid-file "
            "crash would leave mtime-stamped partials that skip forever (#2183)"
        )

    def test_cleans_partial_drawers_after_batch_upsert_failure(self, monkeypatch, tmp_path):
        """A failed later batch must not leave mtime-stamped partials (#2183)."""
        import mempalace.convo_miner as convo_miner

        class FailingCol:
            def __init__(self):
                self.records = []
                self.upsert_calls = 0
                self.deleted_ids = []

            def get(self, where=None, limit=None, offset=0, include=None, ids=None, **kwargs):
                if ids is not None:
                    return {"ids": [], "metadatas": []}
                records = self.records
                if where and "source_file" in where:
                    records = [
                        r
                        for r in records
                        if r["metadata"].get("source_file") == where["source_file"]
                    ]
                page = records[offset : offset + (limit or len(records))]
                return {
                    "ids": [r["id"] for r in page],
                    "metadatas": [r["metadata"] for r in page],
                }

            def delete(self, ids=None, where=None, **kwargs):
                if ids:
                    self.deleted_ids.extend(ids)
                    id_set = set(ids)
                    self.records = [r for r in self.records if r["id"] not in id_set]
                    return
                if where and "source_file" in where:
                    src = where["source_file"]
                    self.records = [
                        r for r in self.records if r["metadata"].get("source_file") != src
                    ]

            def upsert(self, documents, ids, metadatas):
                self.upsert_calls += 1
                if self.upsert_calls == 2:
                    raise RuntimeError("simulated second-batch failure")
                self.records.extend(
                    {"id": drawer_id, "metadata": metadata}
                    for drawer_id, metadata in zip(ids, metadatas)
                )

        source = tmp_path / "chat.txt"
        source.write_text("content\n", encoding="utf-8")
        chunks = [{"content": f"chunk {i} " * 20, "chunk_index": i} for i in range(3)]
        col = FailingCol()
        monkeypatch.setattr(convo_miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
        monkeypatch.setattr(
            convo_miner, "file_already_mined", lambda collection, source_file, **kwargs: False
        )
        monkeypatch.setattr(convo_miner, "mine_lock", lambda source_file: contextlib.nullcontext())
        monkeypatch.setattr(convo_miner, "_detect_hall_cached", lambda content: "conversations")

        with pytest.raises(RuntimeError, match="second-batch failure"):
            _file_chunks_locked(col, str(source), chunks, "wing", "general", "agent", "exchange")

        assert col.records == [], (
            "partial convo drawers survived a mid-file upsert failure — the "
            "next mine would skip this incomplete file forever (#2183)"
        )
        assert col.deleted_ids, "cleanup did not delete the partial drawer ids"


class TestSourceFileDeleteIds:
    """#104: the sweeper writes drawers with no extract_mode at all
    (ingest_mode="sweep"). convo_miner's default exchange-mode purge
    must not scoop those up — they were never meant to carry
    extract_mode, unlike a genuine legacy pre-schema convo_miner row."""

    def test_excludes_sweeper_rows_from_exchange_mode_purge(self):
        class FakeCol:
            def get(self, where=None, limit=None, offset=0, include=None):
                if offset > 0:
                    return {"ids": [], "metadatas": []}
                return {
                    "ids": ["sweep_1", "exchange_1", "legacy_1"],
                    "metadatas": [
                        {"ingest_mode": "sweep", "session_id": "s1", "role": "user"},
                        {"ingest_mode": "convos", "extract_mode": "exchange"},
                        {"source_file": "chat.txt"},  # pre-ingest_mode legacy row
                    ],
                }

        delete_ids = _source_file_delete_ids(FakeCol(), "chat.txt", "exchange")

        assert "sweep_1" not in delete_ids, (
            "sweeper's drawer was scooped into convo_miner's default "
            "exchange-mode purge and would be deleted on the next re-mine"
        )
        assert "exchange_1" in delete_ids
        assert "legacy_1" in delete_ids


class TestExtractAuthoredAt:
    """authored_at = max per-line ``timestamp`` in a transcript (real authored date,
    independent of mine time). Both Claude Code and Codex JSONL carry a top-level
    ISO-8601 ``timestamp`` per line."""

    def test_returns_latest_timestamp(self, tmp_path):
        f = tmp_path / "session.jsonl"
        f.write_text(
            '{"type": "user", "timestamp": "2026-06-21T10:00:00.000Z"}\n'
            '{"type": "assistant", "timestamp": "2026-06-23T14:30:00.000Z"}\n'
            '{"type": "user", "timestamp": "2026-06-22T09:00:00.000Z"}\n'
        )
        assert _extract_authored_at(f) == "2026-06-23T14:30:00.000Z"

    def test_ignores_lines_without_timestamp(self, tmp_path):
        f = tmp_path / "session.jsonl"
        f.write_text(
            '{"type": "summary", "summary": "x"}\n'
            '{"type": "assistant", "timestamp": "2026-06-23T14:30:00.000Z"}\n'
        )
        assert _extract_authored_at(f) == "2026-06-23T14:30:00.000Z"

    def test_tolerates_blank_and_malformed_lines(self, tmp_path):
        f = tmp_path / "session.jsonl"
        f.write_text(
            "\n"
            "not json\n"
            "[1, 2, 3]\n"  # valid JSON, but no .get()
            '{"timestamp": "2026-06-25T00:00:00.000Z"}\n'
        )
        assert _extract_authored_at(f) == "2026-06-25T00:00:00.000Z"

    def test_none_for_non_jsonl(self, tmp_path):
        f = tmp_path / "notes.md"
        f.write_text("# heading\n")
        assert _extract_authored_at(f) is None

    def test_none_when_no_timestamps(self, tmp_path):
        f = tmp_path / "session.jsonl"
        f.write_text('{"type": "user", "content": "hi"}\n')
        assert _extract_authored_at(f) is None

    def test_none_for_missing_file(self, tmp_path):
        assert _extract_authored_at(tmp_path / "absent.jsonl") is None

    def test_non_string_timestamp_does_not_crash(self, tmp_path):
        # A non-string timestamp must be skipped, not raise TypeError on compare.
        f = tmp_path / "session.jsonl"
        f.write_text(
            '{"type": "user", "timestamp": 1234567890}\n'
            '{"type": "assistant", "timestamp": {"nested": true}}\n'
            '{"type": "user", "timestamp": "2026-06-24T00:00:00.000Z"}\n'
        )
        assert _extract_authored_at(f) == "2026-06-24T00:00:00.000Z"

    def test_only_non_string_timestamps_returns_none(self, tmp_path):
        f = tmp_path / "session.jsonl"
        f.write_text('{"timestamp": 1}\n{"timestamp": false}\n')
        assert _extract_authored_at(f) is None


def test_scan_convos_accepts_one_file_without_scanning_siblings(
    tmp_path,
):
    selected = tmp_path / "selected.jsonl"
    sibling = tmp_path / "sibling.jsonl"

    selected.write_text(
        '{"type": "user"}\n',
        encoding="utf-8",
    )
    sibling.write_text(
        '{"type": "user"}\n',
        encoding="utf-8",
    )

    assert scan_convos(str(selected)) == [selected.resolve()]


class _IncrementalFakeCol:
    """Stateful in-memory collection for the incremental re-mine tests (#414).

    Tracks every document handed to ``upsert`` (the embed proxy — the
    embedding wrapper only computes vectors for upserted documents), every
    metadata-only ``update`` and every ``delete``.
    """

    def __init__(self, records=None):
        # id -> {"document": str, "metadata": dict}
        self.records = dict(records or {})
        self.upserted_docs: list = []
        self.upserted_ids: list = []
        self.update_calls: list = []
        self.deleted_ids: list = []
        self.fail_get_with_documents = False
        self.fail_update = False
        self.fail_upsert_on_call = None
        self._upsert_calls = 0

    def get(self, ids=None, where=None, limit=None, offset=0, include=None, **kwargs):
        include = include or []
        if self.fail_get_with_documents and "documents" in include:
            raise RuntimeError("simulated backend error on document fetch")
        if ids is not None:
            rows = [(i, self.records[i]) for i in ids if i in self.records]
        else:
            rows = list(self.records.items())
            if where and "source_file" in where:
                rows = [
                    (i, r)
                    for i, r in rows
                    if r["metadata"].get("source_file") == where["source_file"]
                ]
        page = rows[offset : offset + (limit or len(rows))]
        out = {"ids": [i for i, _ in page], "metadatas": [r["metadata"] for _, r in page]}
        if "documents" in include:
            out["documents"] = [r["document"] for _, r in page]
        return out

    def delete(self, ids=None, where=None, **kwargs):
        for i in ids or []:
            self.deleted_ids.append(i)
            self.records.pop(i, None)

    def upsert(self, documents, ids, metadatas):
        self._upsert_calls += 1
        if self.fail_upsert_on_call == self._upsert_calls:
            raise RuntimeError("simulated upsert failure")
        for doc, drawer_id, meta in zip(documents, ids, metadatas):
            self.upserted_docs.append(doc)
            self.upserted_ids.append(drawer_id)
            self.records[drawer_id] = {"document": doc, "metadata": dict(meta)}

    def update(self, ids, metadatas=None, documents=None, embeddings=None):
        if self.fail_update:
            raise RuntimeError("simulated update failure")
        self.update_calls.append(list(ids))
        for drawer_id, meta in zip(ids, metadatas or []):
            if drawer_id in self.records:
                self.records[drawer_id]["metadata"].update(meta)


def _chunks(n, prefix="chunk"):
    return [{"content": f"{prefix} {i} " * 20, "chunk_index": i} for i in range(n)]


class TestIncrementalReMine:
    """#414: a re-mine of an appended transcript embeds only the new chunks."""

    @pytest.fixture(autouse=True)
    def _patch(self, monkeypatch, tmp_path):
        import mempalace.convo_miner as convo_miner

        monkeypatch.setattr(
            convo_miner, "file_already_mined", lambda collection, source_file, **kwargs: False
        )
        monkeypatch.setattr(convo_miner, "mine_lock", lambda source_file: contextlib.nullcontext())
        monkeypatch.setattr(convo_miner, "_detect_hall_cached", lambda content: "conversations")
        monkeypatch.setattr(convo_miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
        self.source = tmp_path / "session.jsonl"
        self.source.write_text("x\n", encoding="utf-8")
        self.src = str(self.source)

    def _mine(self, col, chunks, **kwargs):
        return _file_chunks_locked(
            col, self.src, chunks, "wing", "general", "agent", "exchange", **kwargs
        )

    def test_remine_embeds_only_new_chunks(self):
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(5))
        assert len(col.upserted_docs) == 5
        col.upserted_docs.clear()
        col.upserted_ids.clear()

        drawers, _rooms, skipped = self._mine(col, _chunks(8))

        assert skipped is False
        assert drawers == 3, "only the 3 appended chunks should be written"
        assert [d.split()[1] for d in col.upserted_docs] == ["5", "6", "7"]
        assert col.deleted_ids == [], "no stored drawer is an orphan when a file only grows"
        assert len(col.records) == 8

    def test_remine_refreshes_bookkeeping_on_unchanged_drawers(self):
        import os

        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3), authored_at="2026-01-01T00:00:00", content_hash="h1")
        old = {i: dict(r["metadata"]) for i, r in col.records.items()}

        future = 4_000_000_000.0
        os.utime(self.source, (future, future))
        self._mine(col, _chunks(4), authored_at="2026-02-02T00:00:00", content_hash="h2")

        metas = [r["metadata"] for r in col.records.values()]
        assert len(metas) == 4
        assert {m["chunk_total"] for m in metas} == {4}, "one coherent chunk_total group"
        assert {m["source_mtime"] for m in metas} == {future}, "one coherent source_mtime group"
        assert {m["authored_at"] for m in metas} == {"2026-02-02T00:00:00"}
        chunk0 = next(
            r["metadata"] for r in col.records.values() if r["metadata"]["chunk_index"] == 0
        )
        assert chunk0["content_hash"] == "h2", "chunk-0 content_hash tracks the whole file"
        # Unchanged rows keep their original filed_at and entities.
        for drawer_id, before in old.items():
            after = col.records[drawer_id]["metadata"]
            assert after["filed_at"] == before["filed_at"]
            assert after["entities"] == before["entities"]
        assert sum(len(ids) for ids in col.update_calls) == 3

    def test_unchanged_drawers_from_an_older_chunker_are_stamped_current(self):
        """Upstream #2591: an exchange drawer without convo_chunker_version is stale. A re-mine whose chunks come out
        byte-identical takes the metadata-only refresh, which must stamp the current version too, or chunk 0's
        content_hash stays invisible to prefetch_content_hashes (fork, found on the final-gate scratch re-mine)."""
        import os

        from mempalace.palace import CONVO_CHUNKER_VERSION

        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3), content_hash="h1")
        for r in col.records.values():
            r["metadata"].pop("convo_chunker_version", None)  # as an older chunker filed them
        future = 4_000_000_000.0
        os.utime(self.source, (future, future))
        self._mine(col, _chunks(3), content_hash="h1")
        refreshed = [col.records[i]["metadata"] for ids in col.update_calls for i in ids]
        assert refreshed, "the unchanged drawers were refreshed"
        assert {m.get("convo_chunker_version") for m in refreshed} == {CONVO_CHUNKER_VERSION}

    def test_touched_but_unchanged_file_embeds_nothing(self):
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(5))
        col.upserted_docs.clear()

        drawers, _rooms, skipped = self._mine(col, _chunks(5))

        assert skipped is False
        assert drawers == 0
        assert col.upserted_docs == []
        assert col.deleted_ids == []
        assert sum(len(ids) for ids in col.update_calls) == 5

    def test_changed_chunk_is_re_embedded(self):
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3))
        col.upserted_docs.clear()

        chunks = _chunks(3)
        chunks[1]["content"] = "rewritten by /compact " * 5
        self._mine(col, chunks)

        assert col.upserted_docs == ["rewritten by /compact " * 5]

    def test_shrunk_file_deletes_only_orphans(self):
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(6))
        ids_before = dict(zip(range(6), col.upserted_ids))
        col.upserted_docs.clear()

        self._mine(col, _chunks(4))

        assert sorted(col.deleted_ids) == sorted([ids_before[4], ids_before[5]])
        assert col.upserted_docs == []
        assert len(col.records) == 4

    def test_registry_sentinel_is_not_purged_as_orphan(self):
        from mempalace.ids import make_convo_sentinel_id

        sentinel = make_convo_sentinel_id(self.src, "exchange")
        col = _IncrementalFakeCol(
            {
                sentinel: {
                    "document": f"[registry] {self.src}",
                    "metadata": {
                        "source_file": self.src,
                        "ingest_mode": "registry",
                        "extract_mode": "exchange",
                    },
                }
            }
        )
        self._mine(col, _chunks(2))
        assert sentinel not in col.deleted_ids
        assert sentinel in col.records

    def test_nul_stripped_stored_document_counts_as_unchanged(self):
        col = _IncrementalFakeCol()
        chunks = _chunks(2)
        chunks[0]["content"] = "tool output \x00 with NUL " * 5
        self._mine(col, chunks)
        # Simulate the backend's write-boundary NUL strip.
        for r in col.records.values():
            r["document"] = r["document"].replace("\x00", "")
        col.upserted_docs.clear()

        self._mine(col, chunks)

        assert col.upserted_docs == [], "NUL-stripped storage must not force a re-embed"

    def test_redacted_stored_document_counts_as_unchanged_on_a_grown_file(self):
        # Every backend write redacts secrets (#596), so a chunk that carried one is stored redacted and never
        # byte-matches the raw chunk again. Without this, each re-mine of a growing transcript re-embedded and
        # rewrote every such chunk: a full non-HOT row write through all 13 drawer indexes, measured on the
        # palace host 2026-11-29 as 99% of the drawers rewritten in a pass (2.3% of the untouched ones).
        import random
        import string

        from mempalace.redact import redact

        key = "AKIA" + "".join(
            random.Random(7).choice(string.ascii_uppercase + string.digits) for _ in range(16)
        )
        assert redact(key) != key, "precondition: the aws shape takes it"
        col = _IncrementalFakeCol()
        chunks = _chunks(3)
        chunks[1]["content"] = f"the deploy used {key} for the bucket " * 3
        self._mine(col, chunks)
        for r in col.records.values():  # the backend's write-boundary redaction
            r["document"] = redact(r["document"])
        col.upserted_docs.clear()

        grown = chunks + [{"content": "chunk 3 " * 20, "chunk_index": 3}]
        drawers, _rooms, _skipped = self._mine(col, grown)

        assert [d.split()[1] for d in col.upserted_docs] == ["3"], (
            "only the appended chunk is written"
        )
        assert drawers == 1

    def test_prefetch_failure_aborts_the_file_and_deletes_nothing(self):
        # 2026-11-17: the old fallback here purged every drawer and rebuilt; when the rebuild then failed, whole
        # transcripts were left empty. A failed prefetch is now a per-file error the next mine retries.
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3))
        ids_before = set(col.records)
        col.upserted_docs.clear()
        col.fail_get_with_documents = True

        drawers, _rooms, skipped = self._mine(col, _chunks(4))

        assert skipped == "purge_failed"
        assert col.deleted_ids == [], "a failed prefetch must not delete anything"
        assert drawers == 0
        assert set(col.records) == ids_before

    def test_a_failed_write_never_deletes_a_drawer_that_existed_before(self):
        # 2026-11-17: the write-error cleanup deleted every "changed" id; with the refresh fallback (or an edited
        # chunk) that included drawers filed before the pass, and whole transcripts were left empty.
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3))
        before = set(col.records)
        col.upserted_docs.clear()
        col.upserted_ids.clear()
        col.fail_update = True  # the refresh fails: every planned chunk becomes "changed"
        col.fail_upsert_on_call = (
            1 + 2
        )  # the first upsert of this pass (the first mine made 2 calls)

        with pytest.raises(RuntimeError, match="simulated upsert failure"):
            self._mine(col, _chunks(5, prefix="edited"))

        assert not (set(col.deleted_ids) & before), "a drawer filed before the pass was deleted"
        assert before <= set(col.records)

    def test_a_failed_write_never_deletes_a_drawer_stored_under_another_source_file(self):
        # 2026-11-17 11:32: ubox0's drawers were stored with a source_file the redactor had rewritten; the
        # prefetch by the real path saw none of them, the write collided with them, and the cleanup deleted
        # all 17,574 as "created by this pass". Existence is asked by id, never by source_file.
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3))
        before = set(col.records)
        for rec in col.records.values():
            rec["metadata"]["source_file"] = "/elsewhere/[redacted]/chat.jsonl"

        # the pre-write collision scan sees the same ids under another source_file and stops the pass
        from mempalace.collision_scan import CollisionError

        with pytest.raises(CollisionError):
            self._mine(col, _chunks(3))

        assert not (set(col.deleted_ids) & before), "a drawer filed before the pass was deleted"
        assert set(col.records) == before

    def test_a_partial_write_cleanup_keeps_drawers_stored_under_another_source_file(
        self, monkeypatch
    ):
        # xreview r1: past the collision scan, a write that fails after a partial write
        # removes only the ids this pass created; every id that existed before (under any
        # source_file) stays. The lookup batches.
        import mempalace.convo_miner as cm

        monkeypatch.setattr(cm, "assert_no_collisions", lambda *a, **k: None)
        monkeypatch.setattr(cm, "_ID_LOOKUP_BATCH", 2)
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3))  # 2 upsert calls (batch size 2)
        before = set(col.records)
        for rec in col.records.values():
            rec["metadata"]["source_file"] = "/elsewhere/[redacted]/chat.jsonl"
        col.upserted_ids.clear()
        # second pass, 5 chunks, all "changed" (the prefetch sees none): calls 3 (0,1), 4 (2,3), 5 (4) fails
        col.fail_upsert_on_call = 5

        with pytest.raises(RuntimeError, match="simulated upsert failure"):
            self._mine(col, _chunks(5))

        created = [i for i in col.upserted_ids if i not in before]
        assert created, "precondition: the pass wrote a new id before failing"
        assert set(created) <= set(col.deleted_ids), "a row this pass created was kept"
        assert not (set(col.deleted_ids) & before), "a drawer filed before the pass was deleted"
        assert set(col.records) == before

    def test_a_failed_existing_id_lookup_stops_the_file_and_deletes_nothing(self):
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3))
        before = {i: dict(r) for i, r in col.records.items()}
        col.upserted_ids.clear()
        real_get = col.get

        def get(ids=None, **kw):
            if ids is not None:
                raise RuntimeError("simulated id lookup failure")
            return real_get(ids=ids, **kw)

        col.get = get
        drawers, _rooms, skipped = self._mine(col, _chunks(5))

        assert skipped == "purge_failed"
        assert drawers == 0
        assert col.deleted_ids == [] and col.upserted_ids == []
        assert set(col.records) == set(before)

    def test_update_failure_refiles_unchanged_chunks_in_full(self):
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3))
        col.upserted_docs.clear()
        col.fail_update = True

        drawers, _rooms, skipped = self._mine(col, _chunks(4))

        assert skipped is False
        assert drawers == 4, "metadata refresh failed -> every chunk re-filed (never lossy)"
        assert len(col.records) == 4

    def test_mid_pass_failure_keeps_unchanged_drawers_and_drops_new_rows(self):
        col = _IncrementalFakeCol()
        self._mine(col, _chunks(3))
        old_ids = set(col.upserted_ids)
        col.upserted_docs.clear()
        col.upserted_ids.clear()
        # First pass: 3 chunks -> 2 batches (size 2). Second pass adds 3 new
        # chunks -> 2 batches; fail the second of those (upsert call #4).
        col.fail_upsert_on_call = 4

        with pytest.raises(RuntimeError, match="simulated upsert failure"):
            self._mine(col, _chunks(6))

        assert set(col.records) == old_ids, (
            "unchanged drawers must survive a mid-pass crash and the rows written "
            "by the failed pass must be removed"
        )
        # Survivors carry the new chunk_total but are short of it, so the
        # completeness rule re-mines this file next pass (#2183).
        assert all(r["metadata"]["chunk_total"] == 6 for r in col.records.values())
        assert len(col.records) < 6

    def test_general_mode_room_change_orphans_old_id(self):
        col = _IncrementalFakeCol()
        chunks = [{"content": "decided on X " * 10, "chunk_index": 0, "memory_type": "decisions"}]
        _file_chunks_locked(col, self.src, chunks, "wing", None, "agent", "general")
        old_id = col.upserted_ids[0]
        col.upserted_docs.clear()

        chunks[0]["memory_type"] = "problems"
        _file_chunks_locked(col, self.src, chunks, "wing", None, "agent", "general")

        assert col.deleted_ids == [old_id], "a chunk routed to a new room orphans its old id"
        assert len(col.upserted_docs) == 1
        assert list(col.records) != [old_id]


class TestSourceFileStoredDocuments:
    def test_maps_ids_to_documents_and_skips_registry(self):
        from mempalace.convo_miner import _source_file_stored_documents

        class FakeCol:
            def get(self, where=None, limit=None, offset=0, include=None, **kwargs):
                if offset > 0:
                    return {"ids": [], "metadatas": [], "documents": []}
                return {
                    "ids": ["a", "reg", "sweep", "general"],
                    "metadatas": [
                        {"source_file": "chat.txt", "extract_mode": "exchange"},
                        {"source_file": "chat.txt", "ingest_mode": "registry"},
                        {"ingest_mode": "sweep", "session_id": "s1", "role": "user"},
                        {"source_file": "chat.txt", "extract_mode": "general"},
                    ],
                    "documents": ["doc a", "[registry] chat.txt", "sweep doc", "general doc"],
                }

        stored = _source_file_stored_documents(FakeCol(), "chat.txt", "exchange")
        assert stored == {"a": "doc a"}


class TestChunkMatchesStored:
    def test_exact_and_nul_stripped_match(self):
        from mempalace.convo_miner import _chunk_matches_stored

        assert _chunk_matches_stored("abc", "abc")
        assert _chunk_matches_stored("a\x00bc", "abc")
        assert not _chunk_matches_stored("abc", "abd")
        assert not _chunk_matches_stored("abc", None)
        assert not _chunk_matches_stored("abc", "a\x00bc")

    def test_redacted_match(self):
        from mempalace.convo_miner import _chunk_matches_stored
        from mempalace.redact import redact

        key = "AKIA" + "Q7Z3" * 4
        raw = f"creds {key} here"
        assert redact(raw) != raw, "precondition: the aws shape takes it"
        assert _chunk_matches_stored(raw, redact(raw)), "stored redacted = unchanged"
        assert _chunk_matches_stored(raw + "\x00", redact(raw)), (
            "redacted and NUL-stripped = unchanged"
        )
        assert not _chunk_matches_stored(raw, redact("creds changed here")), (
            "a real change still re-files"
        )


class TestSourceDirectoryIdentity:
    """A transcript on a volume that goes away must not have its drawers
    pruned by a witness that was never on that volume (#2320)."""

    def test_the_identity_is_stamped_on_every_chunk(self, monkeypatch):
        import contextlib

        import mempalace.convo_miner as convo_miner

        class FakeCol:
            def __init__(self):
                self.metadatas: list = []

            def get(self, *args, **kwargs):
                return {"ids": []}

            def delete(self, *args, **kwargs):
                pass

            def upsert(self, documents, ids, metadatas):
                self.metadatas.extend(metadatas)

        chunks = [{"content": f"chunk {i} " * 20, "chunk_index": i} for i in range(3)]
        col = FakeCol()
        monkeypatch.setattr(
            convo_miner, "file_already_mined", lambda collection, source_file, **kwargs: False
        )
        monkeypatch.setattr(convo_miner, "mine_lock", lambda source_file: contextlib.nullcontext())
        monkeypatch.setattr(convo_miner, "_detect_hall_cached", lambda content: "conversations")

        _file_chunks_locked(
            col,
            "chat.txt",
            chunks,
            "wing",
            "general",
            "agent",
            "exchange",
            source_dir_ino="1000000",
        )

        assert col.metadatas
        assert all(m["source_dir_ino"] == "1000000" for m in col.metadatas), col.metadatas

    def test_no_identity_leaves_the_key_off(self, monkeypatch):
        import contextlib

        import mempalace.convo_miner as convo_miner

        class FakeCol:
            def __init__(self):
                self.metadatas: list = []

            def get(self, *args, **kwargs):
                return {"ids": []}

            def delete(self, *args, **kwargs):
                pass

            def upsert(self, documents, ids, metadatas):
                self.metadatas.extend(metadatas)

        col = FakeCol()
        monkeypatch.setattr(
            convo_miner, "file_already_mined", lambda collection, source_file, **kwargs: False
        )
        monkeypatch.setattr(convo_miner, "mine_lock", lambda source_file: contextlib.nullcontext())
        monkeypatch.setattr(convo_miner, "_detect_hall_cached", lambda content: "conversations")

        _file_chunks_locked(
            col,
            "chat.txt",
            [{"content": "chunk " * 40, "chunk_index": 0}],
            "w",
            "g",
            "a",
            "exchange",
        )

        assert col.metadatas
        assert all("source_dir_ino" not in m for m in col.metadatas), col.metadatas


def test_mine_convos_passes_the_directory_it_read_from(tmp_path, monkeypatch):
    """The storing half is covered above; this covers the wiring, so removing
    the call in ``_mine_convos_impl`` cannot pass unnoticed (#2320)."""
    from mempalace import convo_miner
    from mempalace import source_identity as si

    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    transcript = transcripts / "session.jsonl"
    transcript.write_text(
        '{"type":"user","message":{"role":"user","content":"'
        + "a conversation long enough to file a drawer " * 6
        + '"},"timestamp":"2026-04-13T10:00:00Z","uuid":"u1","sessionId":"s1"}\n',
        encoding="utf-8",
    )

    seen = {}

    def record(*args, **kwargs):
        seen["source_dir_ino"] = kwargs.get("source_dir_ino")
        # Same shape the real helper returns: (drawers_added, room_delta,
        # skipped), with the middle one a mapping the caller merges.
        return (0, {}, True)

    monkeypatch.setattr(convo_miner, "_file_chunks_locked", record)
    # The stub returns what the real helper returns, so the pass runs to the
    # end and a failure after the recorded call is a failure of this test.
    convo_miner.mine_convos(str(transcripts), str(tmp_path / "palace"))

    assert seen.get("source_dir_ino") == si.directory_identity(transcripts)


class TestSessionManifestFields:
    @staticmethod
    def _line(text, ts, cwd="/w"):
        import json

        return (
            json.dumps(
                {
                    "cwd": cwd,
                    "timestamp": ts,
                    "message": {"role": "user", "content": [{"type": "text", "text": text}]},
                },
                ensure_ascii=False,
            )
            + "\n"
        )

    def test_fields_from_streamed_file(self, tmp_path):
        from mempalace.convo_miner import _session_manifest_fields

        p = tmp_path / "s.jsonl"
        p.write_text(
            self._line("first", "t1") + "not json\n\n" + self._line("last", "t2"),
            encoding="utf-8",
        )
        with p.open("r", encoding="utf-8") as f:
            got = _session_manifest_fields(f)
        assert got == {
            "first_user_msg": "first",
            "last_user_msg": "last",
            "first_ts": "t1",
            "last_ts": "t2",
            "user_count": 2,
            "cwd": "/w",
        }

    def test_raw_unicode_line_separators_stay_one_entry(self, tmp_path):
        # json.dumps(ensure_ascii=False) leaves U+2028/U+2029/U+0085 raw.
        # str.splitlines() broke such a line in two and lost the message.
        from mempalace.convo_miner import _session_manifest_fields

        p = tmp_path / "s.jsonl"
        p.write_text(
            self._line("a b", "t1") + self._line("c\u0085d e", "t2"),
            encoding="utf-8",
        )
        with p.open("r", encoding="utf-8") as f:
            got = _session_manifest_fields(f)
        assert got["user_count"] == 2
        assert got["first_user_msg"] == "a b"
        assert got["last_user_msg"] == "c\u0085d e"

    def test_mine_sessions_does_not_hold_the_whole_file(self, tmp_path, capsys):
        import tracemalloc

        from mempalace.convo_miner import mine_sessions

        filler = "x" * 4000
        body = "".join(self._line(f"{i} {filler}", f"t{i}") for i in range(2500))
        (tmp_path / "big.jsonl").write_text(body, encoding="utf-8")
        size = len(body)  # ~10 MB
        tracemalloc.start()
        try:
            mine_sessions(str(tmp_path), str(tmp_path / "palace"), wing="w", dry_run=True)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert "2500 exchanges" in capsys.readouterr().out
        assert peak < size // 4, (peak, size)


def _old_chunks(paras: list) -> list:
    """What the paragraph chunker filed when it rejoined every paragraph with one blank line (units within
    CHUNK_SIZE)."""
    from mempalace.convo_miner import MIN_CHUNK_SIZE

    out: list = []
    for para in (p.strip() for p in paras):
        if len(para) <= MIN_CHUNK_SIZE and out and len(out[-1]) + 2 + len(para) <= CHUNK_SIZE:
            out[-1] += "\n\n" + para
        else:
            out.append(para)
    return out
