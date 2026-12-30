"""Rule candidates flagged at mining time (#584)."""

import subprocess
import sys
from datetime import date

import pytest

from mempalace import rule_candidates as rc


@pytest.fixture
def rc_env(tmp_path, monkeypatch):
    out = tmp_path / "rc"
    mem = tmp_path / "memory"
    mem.mkdir()
    monkeypatch.setenv("MEMPALACE_RULE_CANDIDATES_DIR", str(out))
    monkeypatch.setenv("MEMPALACE_RULE_MEMORY_GLOB", str(mem / "*.md"))
    monkeypatch.delenv("MEMPALACE_RULE_CANDIDATES", raising=False)
    return out, mem


def _chunk(text):
    return {"content": text, "chunk_index": 0}


DAY = date(2026, 10, 27)


def test_candidate_lines_only_user_rule_lines():
    content = "\n".join(
        [
            "> we should use the good dragon voices for narration",
            "I will always use Piper.",  # assistant line: not the user's words
            "> fix the typo",
            "> <task-notification> always restart </task-notification>",
            "> [Request interrupted by user] never mind",
            "> everything is fine",  # "every" is word-bounded
            "> From now on, merge your own PRs",
        ]
    )
    assert rc.candidate_lines(content) == [
        "> we should use the good dragon voices for narration",
        "> From now on, merge your own PRs",
    ]


def test_rule_lines_checks_every_line_of_a_user_message_and_no_assistant_blockquote():
    from mempalace import normalize as n

    messages = [
        (
            "user",
            "first line of the ask\nmore context\nFrom now on always use the Dragon HD voices.",
        ),
        ("assistant", "> never use Piper for recorded video\nUnderstood."),
        ("user", "<task-notification> always restart </task-notification>\nok, every time"),
        ("user", "We should use the good dragon voices."),
    ]
    with n.collect_user_messages() as got:
        transcript = n._messages_to_transcript(messages, spellcheck=False)
    assert got == [text for role, text in messages if role == "user"]
    # The rendered transcript marks only the first line of each user message.
    assert "> first line of the ask\nmore context\nFrom now on" in transcript
    assert rc.rule_lines(got) == [
        "From now on always use the Dragon HD voices.",  # third line: bare in the transcript
        "ok, every time",
        "> We should use the good dragon voices.",  # first line: carries the marker
    ]
    # The fallback cannot tell the third line from the reply, and takes the
    # assistant's blockquote for the user's: that is why the messages are used.
    assert rc.candidate_lines(transcript) == [
        "> never use Piper for recorded video",
        "> We should use the good dragon voices.",
    ]
    # Outside the block nothing is collected and nothing is kept.
    assert n.USER_MESSAGE_SINK.get() is None


def test_flag_chunks_with_user_messages_lists_under_the_holding_drawer(rc_env):
    out, _mem = rc_env
    user_messages = [
        "first line of the ask\nFrom now on always use the Dragon HD voices.",
        "We should use the good dragon voices.",
        "never mind, this drawer did not change",
    ]
    items = [
        (
            _chunk(
                "> first line of the ask\nFrom now on always use the Dragon HD voices.\n"
                "> never use Piper for recorded video\nUnderstood."
            ),
            "planning",
            "drawer_a",
        ),
        (_chunk("> We should use the good dragon voices.\nok"), "planning", "drawer_b"),
    ]
    n = rc.flag_chunks(items, "money", "/x/session.jsonl", today=DAY, user_messages=user_messages)
    assert n == 2
    text = (out / "rule-candidates-2026-10-27.md").read_text()
    assert (
        "`drawer_a` · money/planning · session.jsonl\n  From now on always use the Dragon HD voices.\n"
        in text
    )
    assert (
        "`drawer_b` · money/planning · session.jsonl\n  > We should use the good dragon voices.\n"
        in text
    )
    assert "Piper" not in text  # the assistant's blockquote
    assert "never mind" not in text  # the user's, but no changed chunk holds it


def test_flag_chunks_writes_verbatim_with_drawer_id(rc_env):
    out, _mem = rc_env
    items = [
        (_chunk("> we should use the good dragon voices\nok"), "planning", "drawer_a"),
        (_chunk("> what time is it\nnoon"), "planning", "drawer_b"),
    ]
    n = rc.flag_chunks(items, "money", "/x/session.jsonl", today=DAY)
    assert n == 1
    text = (out / "rule-candidates-2026-10-27.md").read_text()
    assert text.startswith("# Rule candidates 2026-10-27\n")
    assert "`drawer_a` · money/planning · session.jsonl" in text
    assert "  > we should use the good dragon voices\n" in text
    assert "drawer_b" not in text


def test_flag_chunks_dedupes_across_passes_and_days(rc_env):
    out, _mem = rc_env
    items = [(_chunk("> Never commit secrets"), "r", "drawer_a")]
    assert rc.flag_chunks(items, "w", "s.jsonl", today=DAY) == 1
    assert rc.flag_chunks(items, "w", "s.jsonl", today=DAY) == 0
    assert rc.flag_chunks(items, "w", "s.jsonl", today=date(2026, 10, 28)) == 0
    assert not (out / "rule-candidates-2026-10-28.md").exists()
    assert (out / "rule-candidates-2026-10-27.md").read_text().count("drawer_a") == 1


def test_flag_chunks_drops_lines_covered_by_a_memory_slug(rc_env):
    out, mem = rc_env
    (mem / "a.md").write_text("---\nname: feedback_signature_on_file\ntype: feedback\n---\nbody\n")
    items = [
        (_chunk("> never place my signature unless the file is named"), "r", "drawer_sig"),
        (_chunk("> always use dragon voices for videos"), "r", "drawer_voice"),
    ]
    assert rc.flag_chunks(items, "w", "s.jsonl", today=DAY) == 1
    text = (out / "rule-candidates-2026-10-27.md").read_text()
    assert "drawer_voice" in text
    assert "drawer_sig" not in text


def test_matching_slug_is_fuzzy_and_needs_two_words():
    assert rc.matching_slug("always use dragon voices", ["feedback_dragon_voice"]) == (
        "feedback_dragon_voice"
    )
    assert rc.matching_slug("always use dragon voices", ["feedback_dragon_piper"]) is None
    # A one-word slug would match too much.
    assert rc.matching_slug("always use dragon voices", ["dragon"]) is None


def test_flag_chunks_skips_subagent_transcripts_and_can_be_disabled(rc_env, monkeypatch):
    out, _mem = rc_env
    items = [(_chunk("> always run the tests"), "r", "drawer_a")]
    assert rc.flag_chunks(items, "w", "/p/abc/subagents/agent-1.jsonl", today=DAY) == 0
    monkeypatch.setenv("MEMPALACE_RULE_CANDIDATES", "0")
    assert rc.flag_chunks(items, "w", "/p/abc/main.jsonl", today=DAY) == 0
    assert not out.exists()


def test_flag_chunks_never_raises(rc_env, monkeypatch):
    out, _mem = rc_env
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("a file where the directory should be")
    items = [(_chunk("> always run the tests"), "r", "drawer_a")]
    assert rc.flag_chunks(items, "w", "s.jsonl", today=DAY) == 0


def test_list_files_since(rc_env):
    out, _mem = rc_env
    for day in (date(2026, 10, 26), date(2026, 10, 27), date(2026, 10, 28)):
        rc.flag_chunks([(_chunk(f"> always {day}"), "r", f"d{day}")], "w", "s", today=day)
    got = [p.name for p in rc.list_files(date(2026, 10, 27))]
    assert got == ["rule-candidates-2026-10-27.md", "rule-candidates-2026-10-28.md"]


def _cli(*argv, env=None):
    return subprocess.run(
        [sys.executable, "-m", "mempalace.cli", *argv],
        capture_output=True,
        text=True,
        env=env,
    )


def test_cli_rules_since_lists_candidates(rc_env):
    import os

    out, _mem = rc_env
    rc.flag_chunks([(_chunk("> from now on use dragon"), "r", "drawer_x")], "w", "s", today=DAY)
    env = dict(os.environ)
    ok = _cli("rules", "--since", "2026-10-27", env=env)
    assert ok.returncode == 0, ok.stderr
    assert "`drawer_x`" in ok.stdout
    assert "> from now on use dragon" in ok.stdout
    later = _cli("rules", "--since", "2026-10-28", env=env)
    assert later.returncode == 0
    assert "drawer_x" not in later.stdout
    bad = _cli("rules", "--since", "yesterday", env=env)
    assert bad.returncode == 2


def test_cli_rules_without_since_still_needs_identity():
    result = _cli("rules", "--host", "mac")
    assert result.returncode == 2
    assert "--harness" in result.stderr and "--project" in result.stderr


def _claude_code_jsonl(turns):
    import json

    lines = []
    for i, (role, text) in enumerate(turns):
        lines.append(
            json.dumps(
                {
                    "type": role,
                    "uuid": f"u{i}",
                    "timestamp": f"2026-10-27T12:0{i}:00Z",
                    "sessionId": "s1",
                    "message": {"role": role, "content": [{"type": "text", "text": text}]},
                }
            )
        )
    return "\n".join(lines) + "\n"


def test_mining_a_transcript_flags_a_rule_on_a_later_line_of_a_user_message(rc_env, tmp_path):
    import chromadb

    from mempalace.convo_miner import mine_convos

    out, _mem = rc_env
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    (convo_dir / "session.jsonl").write_text(
        _claude_code_jsonl(
            [
                ("user", "What voice did the video use?"),
                ("assistant", "Piper, the local one."),
                (
                    "user",
                    "That was the Nebius contest video.\nIt went out already.\n"
                    "From now on every recorded video uses the Dragon HD voices.",
                ),
                ("assistant", "> never use Piper for recorded video\nNoted, filed."),
                ("user", "How long is it?"),
                ("assistant", "Ninety seconds."),
            ]
        )
    )
    palace_path = str(tmp_path / "palace")
    mine_convos(str(convo_dir), palace_path, wing="money")

    files = rc.list_files()
    assert len(files) == 1
    text = files[0].read_text()
    assert "  From now on every recorded video uses the Dragon HD voices.\n" in text
    assert "Piper" not in text  # the assistant's blockquote is not the user's

    col = chromadb.PersistentClient(path=palace_path).get_collection("mempalace_drawers")
    ids = col.get()["ids"]
    listed = [i for i in ids if f"`{i}`" in text]
    assert len(listed) == 1
    doc = col.get(ids=listed)["documents"][0]
    assert "From now on every recorded video uses the Dragon HD voices." in doc


def test_mining_a_conversation_flags_its_rule_lines(rc_env, tmp_path):
    import chromadb

    from mempalace.convo_miner import mine_convos

    out, _mem = rc_env
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    (convo_dir / "chat.txt").write_text(
        "> What voice did the video use?\nPiper, the local one.\n\n"
        "> We should use the good dragon voices for every recorded video.\n"
        "Noted.\n\n> How long is it?\nNinety seconds.\n"
    )
    palace_path = str(tmp_path / "palace")
    mine_convos(str(convo_dir), palace_path, wing="money")

    files = rc.list_files()
    assert len(files) == 1
    text = files[0].read_text()
    assert "  > We should use the good dragon voices for every recorded video.\n" in text
    assert "What voice" not in text

    col = chromadb.PersistentClient(path=palace_path).get_collection("mempalace_drawers")
    ids = col.get()["ids"]
    listed = [i for i in ids if f"`{i}`" in text]
    assert len(listed) == 1
    doc = col.get(ids=listed)["documents"][0]
    assert "We should use the good dragon voices" in doc

    # A re-mine of the unchanged file lists nothing new.
    mine_convos(str(convo_dir), palace_path, wing="money")
    assert files[0].read_text() == text


# CodeRabbit on mp#658 (review 6036149254): three inline findings.


def test_cr_a_rule_inside_a_harness_injected_block_is_not_the_users(rc_env):
    """4677508070: the inner lines of a complete <tag>...</tag> block are harness text."""
    out, _mem = rc_env
    msg = "<task-notification>\nAlways restart the service.\n</task-notification>\nFrom now on we should use Piper."
    items = [(_chunk("> " + msg), "planning", "drawer_a")]
    n = rc.flag_chunks(items, "money", "/x/session.jsonl", today=DAY, user_messages=[msg])
    assert n == 1
    text = (out / "rule-candidates-2026-10-27.md").read_text()
    assert "restart the service" not in text
    assert (
        "  From now on we should use Piper.\n" in text
    )  # outside the block, still the user's (not line 1)


def test_cr_a_rule_line_cut_across_two_chunks_is_still_listed(rc_env):
    """4677508082: the chunker cut the line in two; the candidate goes to the first chunk that holds part of it."""
    out, _mem = rc_env
    line = "Always " + "test " * 180 + "before merging."
    first, second = line[:500], line[500:]
    items = [
        (_chunk("> " + first), "planning", "drawer_a"),
        (_chunk(second), "planning", "drawer_b"),
    ]
    n = rc.flag_chunks(items, "money", "/x/session.jsonl", today=DAY, user_messages=[line])
    assert n == 1
    text = (out / "rule-candidates-2026-10-27.md").read_text()
    assert "`drawer_a` · money/planning" in text


def test_cr_a_format_with_roles_but_no_user_message_never_falls_back_to_blockquotes(rc_env):
    """4677508090: a Gemini conversation of model messages only: an assistant '> Always ...' is not the user's."""
    from mempalace.normalize import _messages_to_transcript, collect_user_messages

    out, _mem = rc_env
    with collect_user_messages() as got:
        transcript = _messages_to_transcript(
            [("assistant", "> Always use Piper"), ("assistant", "ok")]
        )
    assert got == []
    items = [(_chunk(transcript), "planning", "drawer_a")]
    n = rc.flag_chunks(items, "money", "/x/session.json", today=DAY, user_messages=got)
    assert n == 0
    assert not out.exists() or not any(out.iterdir())


def test_the_incremental_render_feeds_the_collector():
    """The checkpointed Claude Code read renders through _render_piece (rebase onto main)."""
    from mempalace.normalize import _render_pieces_draining, collect_user_messages

    with collect_user_messages() as got:
        _render_pieces_draining(
            [("u", "Always x"), ("l", "reply"), ("l", "\n\n")], spellcheck=False
        )
    assert got == ["Always x"]
    assert getattr(got, "had_roles", False) is True


def test_a_short_chunk_line_does_not_claim_a_rule_no_changed_chunk_holds(rc_env):
    """The cut-line fallback needs a real piece: a chunk's "use the" or a blank line is not one."""
    out, _mem = rc_env
    msg = "From now on always use the Dragon HD voices."
    items = [(_chunk("> what time is it\n\nuse the\nnoon"), "planning", "drawer_a")]
    n = rc.flag_chunks(items, "money", "/x/session.jsonl", today=DAY, user_messages=[msg])
    assert n == 0


def test_cr_a_short_tail_cut_into_the_only_changed_chunk_is_listed(rc_env):
    """4677508082 follow-up: CodeRabbit's hard cut leaves 10 characters in the new drawer; it still holds the line."""
    from mempalace.convo_miner import _split_bounded

    out, _mem = rc_env
    msg = "Always " + "x" * 791 + "y" * 10
    head, tail = _split_bounded("> " + msg + "\nok", 800)
    assert tail.startswith("y" * 10 + "\n")  # the cut the review describes
    items = [(_chunk(tail), "planning", "drawer_b")]  # the first drawer is unchanged this pass
    n = rc.flag_chunks(
        items,
        "money",
        "/x/session.jsonl",
        today=DAY,
        user_messages=[msg],
        file_chunks=[(_chunk(head), "planning", "drawer_a"), *items],
    )
    assert n == 1
    assert "`drawer_b` · money/planning" in (out / "rule-candidates-2026-10-27.md").read_text()


def test_a_short_head_cut_into_the_only_changed_chunk_is_listed(rc_env):
    """The other side of a cut: a changed drawer that ends with the line's first words holds it."""
    out, _mem = rc_env
    msg = "Always run the tests before pushing."
    items = [(_chunk("> what now\nok\n> Always run "), "planning", "drawer_a")]
    tail = (_chunk("the tests before pushing.\nok"), "planning", "drawer_b")
    n = rc.flag_chunks(
        items,
        "money",
        "/x/session.jsonl",
        today=DAY,
        user_messages=[msg],
        file_chunks=[*items, tail],
    )
    assert n == 1
    assert "`drawer_a` · money/planning" in (out / "rule-candidates-2026-10-27.md").read_text()


def test_a_bare_marker_or_blank_edge_line_does_not_claim_a_rule(rc_env):
    """A chunk ending with a lone '>' or starting with a blank line holds no piece of the rule."""
    _out, _mem = rc_env
    msg = "From now on always use the Dragon HD voices."
    items = [
        (_chunk("> what time is it\n>"), "planning", "drawer_a"),
        (_chunk("\nnoon"), "planning", "drawer_b"),
    ]
    assert rc.flag_chunks(items, "money", "/x/session.jsonl", today=DAY, user_messages=[msg]) == 0


def test_a_middle_slice_of_a_line_cut_three_ways_is_listed(rc_env):
    """A line longer than two drawers: only its middle slice is in the changed drawer."""
    from mempalace.convo_miner import _split_bounded

    out, _mem = rc_env
    msg = "Always " + "check " * 300 + "the log."
    slices = _split_bounded("> " + msg, 800)
    assert len(slices) == 3
    items = [(_chunk(slices[1]), "planning", "drawer_mid")]
    n = rc.flag_chunks(
        items,
        "money",
        "/x/session.jsonl",
        today=DAY,
        user_messages=[msg],
        file_chunks=[
            (_chunk(slices[0]), "planning", "drawer_head"),
            *items,
            (_chunk(slices[2]), "planning", "drawer_tail"),
        ],
    )
    assert n == 1
    assert "`drawer_mid` · money/planning" in (out / "rule-candidates-2026-10-27.md").read_text()


def test_a_short_edge_line_inside_the_rule_but_not_at_its_end_does_not_claim_it(rc_env):
    """A cut piece sits at the line's start or end; a short edge line found in its middle is no piece."""
    _out, _mem = rc_env
    msg = "From now on always use the Dragon HD voices."
    items = [(_chunk("use the\nok\nDragon"), "planning", "drawer_a")]
    assert rc.flag_chunks(items, "money", "/x/session.jsonl", today=DAY, user_messages=[msg]) == 0


# The list is a plain file outside the palace: it holds no more than the palace stores (row 76bdeb1b).


def _fake_password():
    return "".join(["Zq7", "vK2", "mX9", "tR4", "wL8"])


def _listed(out):
    path = out / "rule-candidates-2026-10-27.md"
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize("with_roles", [True, False], ids=["roles", "quoted-text"])
def test_a_secret_in_a_rule_line_is_listed_redacted(rc_env, with_roles):
    out, _mem = rc_env
    value = _fake_password()
    msg = f"Always log in with password={value} on staging"
    items = [(_chunk(f"> {msg}\nok"), "planning", "drawer_a")]
    n = rc.flag_chunks(
        items, "w", "/x/s.jsonl", today=DAY, user_messages=[msg] if with_roles else None
    )
    assert n == 1
    text = _listed(out)
    assert value not in text
    assert "> Always log in with password=" in text and "[redacted" in text


def test_a_secret_cut_across_two_drawers_is_listed_redacted(rc_env):
    out, _mem = rc_env
    value = _fake_password()
    msg = f"Always log in with password={value} on staging"
    cut = msg.index(value) + 7
    items = [
        (_chunk("> " + msg[:cut]), "planning", "drawer_a"),
        (_chunk(msg[cut:] + "\nok"), "planning", "drawer_b"),
    ]
    assert rc.flag_chunks(items, "w", "/x/s.jsonl", today=DAY, user_messages=[msg]) == 1
    text = _listed(out)
    assert value[:7] not in text and value[7:] not in text
    assert "on staging\n" in text  # the whole line, not only the first drawer's part


def test_a_line_inside_a_multi_line_secret_is_not_listed(rc_env):
    """The redactor takes the whole key block, so no line of the redacted drawer is this one."""
    out, _mem = rc_env
    kind = "PRIVATE " + "KEY"
    # "/" is a base64 character and a word boundary, so this body line reads as a rule.
    body = "MIIE" + "abCD12eF" * 7
    msg = f"here it is\n-----BEGIN {kind}-----\n{body}\n{body[:30]}/never/{body[:27]}\n-----END {kind}-----\nAlways rotate it."
    items = [(_chunk("> " + msg), "planning", "drawer_a")]
    assert rc.flag_chunks(items, "w", "/x/s.jsonl", today=DAY, user_messages=[msg]) == 1
    text = _listed(out)
    assert "/never/" not in text
    assert "  Always rotate it.\n" in text


def test_a_secret_in_the_file_name_is_listed_redacted(rc_env):
    out, _mem = rc_env
    value = _fake_password()
    items = [(_chunk("> Always run the tests"), "r", "drawer_a")]
    assert rc.flag_chunks(items, "w", f"/x/password={value}.jsonl", today=DAY) == 1
    assert value not in _listed(out)


def test_a_failing_redactor_lists_nothing(rc_env, monkeypatch):
    out, _mem = rc_env

    def boom(*_a, **_k):
        raise RuntimeError("no redactor")

    monkeypatch.setattr("mempalace.redact.redact", boom)
    items = [(_chunk("> Always run the tests"), "r", "drawer_a")]
    assert rc.flag_chunks(items, "w", "s.jsonl", today=DAY) == 0
    assert _listed(out) == ""


def test_the_lists_are_readable_by_the_owner_only(rc_env):
    import os
    import stat

    out, _mem = rc_env
    old = os.umask(0o022)
    try:
        rc.flag_chunks([(_chunk("> Always run the tests"), "r", "d")], "w", "s", today=DAY)
    finally:
        os.umask(old)
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    for name in ("rule-candidates-2026-10-27.md", rc.SEEN_FILE):
        assert stat.S_IMODE((out / name).stat().st_mode) == 0o600


def test_cr_a_drawer_that_starts_with_the_same_word_as_the_cut_tail_is_not_taken(rc_env):
    """4677508082, second follow-up: the first changed drawer also starts with "ok"; only the other holds the tail."""
    from mempalace.convo_miner import _split_bounded

    out, _mem = rc_env
    msg = "Always " + "x" * 791 + "ok"
    head, tail = _split_bounded("> " + msg + "\nreply", 800)
    assert tail == "ok\nreply"
    wrong = (_chunk("ok\nunrelated"), "planning", "drawer_wrong")
    right = (_chunk(tail), "planning", "drawer_right")
    n = rc.flag_chunks(
        [wrong, right],
        "money",
        "/x/s.jsonl",
        today=DAY,
        user_messages=[msg],
        file_chunks=[wrong, (_chunk(head), "planning", "drawer_head"), right],
    )
    assert n == 1
    assert "`drawer_right`" in _listed(out)


def test_a_rule_that_is_part_of_another_line_is_not_placed_there(rc_env):
    out, _mem = rc_env
    items = [
        (_chunk("> Why?\nYou said: Never again, twice."), "r", "drawer_wrong"),
        (_chunk("> Go on\nNever again\nok"), "r", "drawer_right"),
    ]
    messages = ["Why?", "Go on\nNever again"]
    assert rc.flag_chunks(items, "w", "s", today=DAY, user_messages=messages) == 1
    assert "`drawer_right`" in _listed(out)


def test_mining_never_lists_a_line_with_a_part_in_a_private_drawer(rc_env, tmp_path):
    """The line is cut in two; the second drawer names a private directory, so it is filed privately."""
    from mempalace.convo_miner import mine_convos

    out, _mem = rc_env
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    line = "Never read " + "the notes " * 78 + "in ~/private/notes aloud"
    turns = [("user", "Every release gets a tag."), ("assistant", "Yes. " + "word " * 40)]
    turns += [("user", "Go on."), ("assistant", "ok " * 40), ("user", line), ("assistant", "ok")]
    (convo_dir / "session.jsonl").write_text(_claude_code_jsonl(turns))
    mine_convos(str(convo_dir), str(tmp_path / "palace"), wing="w")
    text = "".join(p.read_text() for p in rc.list_files())
    assert "Every release gets a tag." in text
    assert "the notes" not in text


def test_mining_places_a_line_whose_first_drawer_did_not_change(rc_env, tmp_path):
    """The transcript grows: only the drawer with the cut line's tail is new, and it is the one listed."""
    import chromadb

    from mempalace.convo_miner import mine_convos

    out, _mem = rc_env
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    line = "Always " + "check " * 140 + "the log."
    turns = [
        ("user", "One?"),
        ("assistant", "ok " * 40),
        ("user", "Two?"),
        ("assistant", "ok " * 40),
    ]
    turns += [("user", line)]
    session = convo_dir / "session.jsonl"
    palace_path = str(tmp_path / "palace")
    session.write_text(_claude_code_jsonl(turns))
    mine_convos(str(convo_dir), palace_path, wing="w")
    for path in [*rc.list_files(), out / rc.SEEN_FILE]:
        path.unlink()
    session.write_text(_claude_code_jsonl(turns + [("assistant", "It was " + "fine " * 40)]))
    mine_convos(str(convo_dir), palace_path, wing="w")
    text = "".join(p.read_text() for p in rc.list_files())
    assert f"  > {line}\n" in text
    col = chromadb.PersistentClient(path=palace_path).get_collection("mempalace_drawers")
    (listed,) = [i for i in col.get()["ids"] if f"`{i}`" in text]
    doc = col.get(ids=[listed])["documents"][0]
    assert "the log.\nIt was fine" in doc and "Always" not in doc


def test_mining_lists_a_secret_redacted_and_no_private_line(rc_env, tmp_path):
    """Through the miner: the real chunker, the real sensitive split and the real call."""
    from mempalace.convo_miner import mine_convos

    out, _mem = rc_env
    value = _fake_password()
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    (convo_dir / "session.jsonl").write_text(
        _claude_code_jsonl(
            [
                ("user", f"Staging login.\nAlways use password={value} there."),
                ("assistant", "Noted. " + "word " * 40),
                ("user", "Every release gets a tag."),
                ("assistant", "Yes. " + "word " * 40),
                # A default sensitive marker: this drawer goes to the private collection.
                ("user", "=== listening started\nNever tell anyone about the call."),
                ("assistant", "Understood. " + "word " * 40),
            ]
        )
    )
    mine_convos(str(convo_dir), str(tmp_path / "palace"), wing="w")
    text = "".join(p.read_text() for p in rc.list_files())
    assert "Every release gets a tag." in text
    assert "Always use password=" in text and value not in text
    assert "about the call" not in text


def test_an_unchanged_copy_of_a_line_does_not_hide_the_changed_one(rc_env):
    """The same words stand in an unchanged drawer first; the new drawer's own line is listed."""
    out, _mem = rc_env
    line = "Always run the tests"
    chunks = [
        (_chunk(f"> {line}\nok"), "r", "drawer_old"),
        (_chunk(f"> {line}\nok"), "r", "drawer_new"),
    ]
    n = rc.flag_chunks(
        [chunks[1]],
        "w",
        "s",
        today=DAY,
        user_messages=[line],
        file_chunks=chunks,
    )
    assert n == 1
    assert "`drawer_new`" in _listed(out)


# Oracle round 1 on mp#658.


def _record(role, text, **flags):
    import json

    message = {"role": role, "content": text}
    return json.dumps({"type": role, "sessionId": "s1", "message": message, **flags}) + "\n"


_COMPACTION = (
    "This session is being continued from a previous conversation that ran out of context.\n"
    "- PROBECOMPACT never print the fake DSNs."
)
_SKILL = "Base directory for this skill: /x/skills/y\n\n# Y\nPROBESKILL always invoke the skill."


def _harness_session():
    """Both kinds of harness record, each beside the user's own words."""
    return [
        _record("user", "Every release gets a tag."),
        _record("assistant", "Yes. " + "word " * 40),
        _record("user", _COMPACTION, isCompactSummary=True),
        _record("user", "From now on use the Dragon voices."),
        _record("assistant", "Noted. " + "word " * 40),
        _record("user", _SKILL, isMeta=True),
        _record("assistant", "Loaded. " + "word " * 40),
        _record("user", "Never push on a Friday."),
        _record("assistant", "Understood. " + "word " * 40),
    ]


_USERS_OWN = [
    "Every release gets a tag.",
    "From now on use the Dragon voices.",
    "Never push on a Friday.",
]
# where each of them stands in _harness_session()
_USERS_OWN_AT = (0, 3, 7)


@pytest.fixture
def small_checkpoints(tmp_path, monkeypatch):
    """Every read of a .jsonl saves a checkpoint, so the next one resumes."""
    from mempalace import jsonl_checkpoint, spellcheck

    monkeypatch.setenv("MEMPALACE_MINE_CHECKPOINT_DIR", str(tmp_path / "checkpoints"))
    monkeypatch.setattr(jsonl_checkpoint, "CHECKPOINT_MIN_BYTES", 0)
    monkeypatch.setattr(spellcheck, "spellcheck_user_text", lambda text, known_names=None: text)


def test_a_full_read_does_not_collect_a_harness_record(tmp_path, small_checkpoints):
    from mempalace.normalize import collect_user_messages, normalize_conversations

    path = tmp_path / "s.jsonl"
    path.write_text("".join(_harness_session()))
    with collect_user_messages() as got:
        (transcript,) = normalize_conversations(str(path))
    assert got == _USERS_OWN
    # the palace keeps both, word for word, as user turns
    assert "> " + _COMPACTION in transcript and "> " + _SKILL in transcript


@pytest.mark.parametrize("cut", range(10))
def test_an_incremental_read_does_not_collect_a_harness_record(tmp_path, small_checkpoints, cut):
    """The read resumes after every record: the harness record is in the closed part, the open turn or the tail."""
    from mempalace.jsonl_checkpoint import read_claude_code_jsonl
    from mempalace.normalize import collect_user_messages, normalize_conversations

    records = _harness_session()
    path = tmp_path / "s.jsonl"
    path.write_text("".join(records[:cut]))
    read_claude_code_jsonl(str(path))
    for upto in range(cut, len(records) + 1):  # the state is saved again after each resume
        with open(path, "a") as fh:
            fh.write("".join(records[upto : upto + 1]))
        with collect_user_messages() as got:
            result = read_claude_code_jsonl(str(path))
        # every resumed read collects what a full read of the same bytes collects (a lone first turn is no transcript
        # yet: nothing), and that is the user's own turns written so far, never a harness record
        full_copy = tmp_path / f"full-{cut}-{upto}.jsonl"
        full_copy.write_text(path.read_text())
        with collect_user_messages() as full:
            read_claude_code_jsonl(str(full_copy))
        own_so_far = [own for own, at in zip(_USERS_OWN, _USERS_OWN_AT) if at <= upto]
        assert got == full == (own_so_far if upto else []), upto
    assert got == _USERS_OWN
    assert result[0] == normalize_conversations(str(path))[0]


def test_a_copied_fold_keeps_its_own_harness_marks():
    from mempalace.normalize import _ClaudeCodeFold

    fold = _ClaudeCodeFold()
    fold.feed(_record("user", _SKILL, isMeta=True))
    other = fold.copy()
    fold.feed(_record("user", _COMPACTION, isCompactSummary=True))
    assert (other.harness, fold.harness) == ({0}, {0, 1})


@pytest.mark.parametrize("in_two_mines", [False, True])
def test_mining_does_not_list_a_harness_record(rc_env, tmp_path, small_checkpoints, in_two_mines):
    import chromadb

    from mempalace.convo_miner import mine_convos

    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    session = convo_dir / "session.jsonl"
    records = _harness_session()
    palace_path = str(tmp_path / "palace")
    # in two mines: the compaction summary is the open turn of the first one's checkpoint
    for part in (records[:3], records[3:]) if in_two_mines else (records,):
        with open(session, "a") as fh:
            fh.write("".join(part))
        mine_convos(str(convo_dir), palace_path, wing="w")
    text = "".join(p.read_text() for p in rc.list_files())
    for line in _USERS_OWN:
        assert line in text
    assert "PROBECOMPACT" not in text and "PROBESKILL" not in text
    col = chromadb.PersistentClient(path=palace_path).get_collection("mempalace_drawers")
    stored = "".join(col.get()["documents"])
    assert "PROBECOMPACT never print" in stored and "PROBESKILL always" in stored


def test_a_conversation_of_harness_records_only_never_falls_back_to_blockquotes(rc_env, tmp_path):
    from mempalace.normalize import collect_user_messages, normalize_conversations

    path = tmp_path / "s.jsonl"
    path.write_text(_record("user", _SKILL, isMeta=True) + _record("assistant", "> Always x\nok"))
    with collect_user_messages() as got:
        (transcript,) = normalize_conversations(str(path))
    assert got == [] and got.had_roles
    assert rc.flag_chunks([(_chunk(transcript), "r", "d")], "w", "s", DAY, got) == 0


def test_wider_modes_of_an_older_directory_and_list_are_tightened(rc_env):
    import stat

    out, _mem = rc_env
    out.mkdir()
    out.chmod(0o755)
    names = ("rule-candidates-2026-10-27.md", rc.SEEN_FILE)
    for name in names:
        (out / name).write_text("")
        (out / name).chmod(0o644)
    assert rc.flag_chunks([(_chunk("> Always run the tests"), "r", "d")], "w", "s", today=DAY) == 1
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    for name in names:
        assert stat.S_IMODE((out / name).stat().st_mode) == 0o600


def test_a_directory_whose_mode_cannot_be_changed_still_gets_the_list(rc_env, monkeypatch):
    """Another user's directory: the list itself is still the owner's only."""

    def refuse(path, mode):
        raise PermissionError(path)

    monkeypatch.setattr(rc.os, "chmod", refuse)
    assert rc.flag_chunks([(_chunk("> Always run the tests"), "r", "d")], "w", "s", today=DAY) == 1


class _CountingText(str):
    """A text that counts the characters its ``find`` may look at."""

    looked = 0

    def find(self, sub, start=0, end=None):
        at = str.find(self, sub, start, len(self) if end is None else end)
        stop = at + len(sub) if at != -1 else min(len(self), len(self) if end is None else end)
        self.looked += max(0, stop - start)
        return at


def test_finding_every_line_reads_the_file_about_once(rc_env):
    """A full re-mine changes every drawer: each line is searched from the one before, not from the top."""
    lines = [f"Always check item {i} of the list" for i in range(400)]
    items = [(_chunk(f"> {line}\n" + "word " * 60), "r", f"d{i}") for i, line in enumerate(lines)]
    chunks = rc._FileChunks(items, {f"d{i}" for i in range(400)})
    chunks.text = _CountingText(chunks.text)
    assert [chunks.locate(f"> {line}")[0] for line in lines] == list(range(400))
    assert chunks.text.looked < 2 * len(chunks.text)


def test_a_line_that_stands_before_the_last_one_found_is_still_found(rc_env):
    """The first line is found late (its own drawer is private), the next one stands before it."""
    items = [
        (_chunk("> Never skip the log\nok"), "r", "d0"),
        (_chunk("> Always run the tests\nok"), "r", "d1"),
    ]
    chunks = rc._FileChunks(items, {"d0", "d1"})
    assert chunks.locate("> Always run the tests")[0] == 1
    assert chunks.locate("> Never skip the log")[0] == 0
    assert chunks.locate("> Always run the tests")[0] == 1
    assert chunks.locate("Never seen") is None
    # the longer line stands right before the shorter one
    chunks = rc._FileChunks(
        [(_chunk("> Always run every test there is\nNever skip"), "r", "d0")], {"d0"}
    )
    assert chunks.locate("Never skip") is not None
    assert chunks.locate("> Always run every test there is") == (0, 0, 0)


# CodeRabbit round on 232dcdb4 (mempalace#658)


@pytest.mark.parametrize("segment", ["Subagents", "SUBAGENTS", "subAgents"])
def test_a_subagent_directory_in_any_case_is_not_the_users(rc_env, segment):
    """The scanner takes a ``Subagents`` directory as a subagent's (convo_miner): its user turns are the orchestrator's."""
    out, _mem = rc_env
    items = [(_chunk("> always run the tests"), "r", "drawer_a")]
    path = f"/p/abc/{segment}/agent-1.jsonl"
    assert rc.flag_chunks(items, "w", path, today=DAY, user_messages=["always run the tests"]) == 0
    assert rc.flag_chunks(items, "w", path, today=DAY) == 0
    assert not out.exists()
    # the exact segment still counts: a directory that only contains the word is not one
    assert rc.flag_chunks(items, "w", "/p/my-subagents-notes/main.jsonl", today=DAY) == 1


def test_an_empty_since_is_an_invalid_date(rc_env):
    import os

    rc.flag_chunks([(_chunk("> from now on use dragon"), "r", "drawer_x")], "w", "s", today=DAY)
    env = dict(os.environ)
    ident = ("--host", "mac", "--harness", "claude-code", "--project", "p")
    for argv in (("rules", "--since", ""), ("rules", "--since", "", *ident)):
        got = _cli(*argv, env=env)
        assert got.returncode == 2, (argv, got.returncode, got.stdout[:200])
        assert "--since wants YYYY-MM-DD" in got.stderr
        assert "drawer_x" not in got.stdout
    assert rc.run_list("") == 2


def test_many_unmatched_openers_are_indexed_once():
    """A pasted HTML message (12,000 ``<br>`` lines) took 2.7 s when each opener searched the rest for its closer."""
    import time

    lines = ["<br>"] * 12000 + ["<note>", "Always hidden", "</note>", "<b>open", "Never shown"]
    t0 = time.perf_counter()
    skip = rc._injected_line_indexes(lines)
    took = time.perf_counter() - t0
    # complete blocks are still skipped, unmatched openers are not blocks
    assert skip == {12000, 12001, 12002}
    assert took < 1.0, f"{took:.2f}s for 12,000 unmatched openers"


def test_a_closer_on_the_opener_line_and_nested_names_keep_their_blocks():
    lines = ["<a>x</a>", "Always one", "<a>", "<ab>", "</ab>", "Always two", "</a>", "<a>"]
    assert rc._injected_line_indexes(lines) == {0, 2, 3, 4, 5, 6}


def test_lines_no_changed_chunk_holds_are_not_each_searched_through_the_file(rc_env):
    """A private section's lines reach the lookup but stand in no chunk given: each must not re-read the shared text."""
    shared = [
        (_chunk(f"> Always check item {i} of the list\n" + "word " * 60), "r", f"d{i}")
        for i in range(400)
    ]
    chunks = rc._FileChunks(shared, {f"d{i}" for i in range(400)})
    chunks.text = _CountingText(chunks.text)
    absent = [f"Never share private note number {i} with anyone" for i in range(400)]
    assert all(chunks.locate(line) is None for line in absent)
    assert chunks.text.looked < 2 * len(chunks.text)


def _old_find(chunks, text, low, high):
    """The search before the index (232dcdb4), kept here as the reference."""
    for run_start, run_end in chunks.runs:
        end = min(high, run_end + len(text) - 1)
        at = str.find(chunks.text, text, max(low, run_start - len(text) + 1), end)
        while at != -1:
            if chunks._is_whole_line(at, at + len(text)):
                return at
            at = str.find(chunks.text, text, at + 1, end)
    return None


@pytest.mark.parametrize("seed", range(40))
def test_the_indexed_search_finds_what_the_full_search_found(seed):
    import random

    rnd = random.Random(seed)
    words = ["Always", "run", "tests", "never", "x", " ", "\t", "\n", "\r\n", "ab", "Always run"]
    contents = [
        "".join(rnd.choice(words) for _ in range(rnd.randint(0, 12)))
        for _ in range(rnd.randint(1, 8))
    ]
    items = [(_chunk(c), "r", f"d{i}") for i, c in enumerate(contents)]
    changed = {f"d{i}" for i in range(len(items)) if rnd.random() < 0.6}
    chunks = rc._FileChunks(items, changed)
    text = chunks.text
    probes = {
        text[a:b].strip(" \t")
        for a in range(len(text))
        for b in range(a + 1, min(len(text), a + 24) + 1)
    }
    probes = sorted(p for p in probes if p and not any(c in "\n\r" for c in p))
    for probe in probes:
        for low, high in (
            (0, len(text)),
            (rnd.randint(0, len(text)), len(text)),
            (0, rnd.randint(0, len(text))),
        ):
            assert chunks._find(probe, low, high) == _old_find(chunks, probe, low, high), (
                contents,
                changed,
                probe,
                low,
                high,
            )


def test_two_mines_sharing_the_list_directory_append_a_line_once(rc_env, monkeypatch):
    """The .seen read, the check and both appends are one step: a second mine waits for the first."""
    import threading

    out, _mem = rc_env
    a_inside, b_done = threading.Event(), threading.Event()
    calls = []
    real = rc.memory_slugs

    def slow_first(pattern=None):
        calls.append(1)
        if len(calls) == 1:
            a_inside.set()
            b_done.wait(1.0)  # the second mine, unserialized, finishes in here
        return real(pattern)

    monkeypatch.setattr(rc, "memory_slugs", slow_first)
    items = [(_chunk("> from now on use dragon"), "r", "drawer_x")]
    got = {}

    def mine(name):
        got[name] = rc.flag_chunks(items, "w", f"/p/{name}.jsonl", today=DAY)
        if name == "b":
            b_done.set()

    a = threading.Thread(target=mine, args=("a",))
    a.start()
    assert a_inside.wait(5)
    b = threading.Thread(target=mine, args=("b",))
    b.start()
    a.join(10)
    b.join(10)
    assert (got["a"], got["b"]) == (1, 0)
    listed = "".join(p.read_text() for p in out.glob(f"{rc.FILE_PREFIX}*.md"))
    assert listed.count("> from now on use dragon") == 1
