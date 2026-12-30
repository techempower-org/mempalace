"""A re-add that stores fewer rows leaves none of the old layout behind (CodeRabbit 6518626674 on #730).

A drawer's id comes from its text, not from how the text was split. The split changes with ``chunk_size`` and with the
redaction rules, so the same text can come back under the same id in fewer rows. ``add_drawer`` wrote the new rows
over the first old ones and left the rest: ``get_drawer`` then returned the text with an old tail repeated after it,
and the next replay called that ``already_exists``.

Throwaway palaces and made-up text only.
"""

import pytest
from _mcp_server_helpers import _get_collection, _patch_mcp_server
from _stale_tail_palace import WORDS, Palace, chunks, with_token, words


@pytest.fixture
def palace(monkeypatch, config, palace_path, kg):
    _patch_mcp_server(monkeypatch, config, kg)
    _client, col = _get_collection(palace_path, create=True)
    del _client
    return Palace(monkeypatch, config, col)


def test_a_larger_chunk_size_leaves_no_old_tail(palace):
    other = palace.add("other " * 400, size=800)["drawer_id"]
    others = palace.rows(other)
    first = palace.add(size=800)
    did = first["drawer_id"]
    assert palace.rows(did) == chunks(7)
    again = palace.add(size=1600)
    assert again["success"] is True and again["drawer_id"] == did and again["chunks"] == 4
    assert palace.rows(did) == chunks(4)
    assert palace.text(did) == WORDS
    assert palace.rows(other) == others, "another drawer's rows are not this one's to delete"
    assert palace.add(size=1600).get("reason") == "already_exists"
    assert palace.rows(did) == chunks(4)


def test_a_new_redaction_rule_leaves_no_unredacted_tail(palace):
    import mempalace.chunk_split as cs
    from mempalace.chunk_split import legacy_chunk_count, storage_chunks

    run = "FAKE " + "zq" * 60
    text = " ".join(f"word{i} {run}" if i % 12 == 0 else f"word{i}" for i in range(600))
    old = len(storage_chunks(text, 800))
    assert old != legacy_chunk_count(text, 800), "the old layout must match neither count"
    did = palace.add(text, size=800)["drawer_id"]
    assert run in palace.text(did)

    before = cs.redact
    palace.monkeypatch.setattr(cs, "redact", lambda t: before(t).replace(run, "[redacted custom]"))
    again = palace.add(text)
    assert again["success"] is True and again["chunks"] < old, again
    assert palace.rows(did) == chunks(again["chunks"])
    assert run not in palace.text(did)
    assert palace.text(did) == cs.redact(text)


def test_text_that_now_fits_one_row_leaves_no_chunks_beside_it(palace):
    from mempalace.mcp_server import tool_list_drawers

    did = palace.add(size=800)["drawer_id"]
    again = palace.add(size=10_000)
    assert again["success"] is True and again["chunks"] == 1
    assert palace.rows(did) == {"": None}
    assert palace.text(did) == WORDS
    assert "chunks" not in tool_list_drawers()["drawers"][0]
    assert palace.add(size=10_000).get("reason") == "already_exists"


def test_a_tail_an_earlier_version_left_is_removed_by_the_next_replay(palace):
    did = palace.add(size=800)["drawer_id"]
    tail = [f"{did}_chunk_{i:06d}" for i in (4, 5, 6)]
    kept = palace.col.get(ids=tail, include=["documents", "metadatas"])
    palace.add(size=1600)
    palace.col.upsert(ids=kept["ids"], documents=kept["documents"], metadatas=kept["metadatas"])
    assert palace.text(did) != WORDS, "precondition: a whole new layout with an old tail after it"
    assert palace.add(size=1600).get("reason") != "already_exists"
    assert palace.rows(did) == chunks(4)
    assert palace.text(did) == WORDS


def test_an_old_layout_with_no_split_total_is_replaced_whole(palace):
    did = palace.add(size=800)["drawer_id"]
    got = palace.col.get(where={"parent_drawer_id": did}, include=["documents", "metadatas"])
    palace.col.delete(ids=got["ids"])
    bare = [{k: v for k, v in m.items() if k != "split_total"} for m in got["metadatas"]]
    palace.col.upsert(ids=got["ids"], documents=got["documents"], metadatas=bare)
    assert palace.rows(did) == {k: None for k in chunks(7)}
    again = palace.add(size=1600)
    assert again["success"] is True and palace.rows(did) == chunks(4)
    assert palace.text(did) == WORDS


@pytest.mark.parametrize("size", [1600, 10_000])
def test_the_old_rows_stay_when_the_new_ones_do_not_land(palace, size):
    did = palace.add(size=800)["drawer_id"]

    def drops_the_last(real, *, ids, documents, metadatas=None, embeddings=None):
        if len(ids) > 1:
            real(ids=ids[:-1], documents=documents[:-1], metadatas=metadatas[:-1])

    deleted = []
    restore = palace.wrap(upsert=drops_the_last, delete=lambda real, **kw: deleted.append(kw))
    got = palace.add(size=size)
    assert got["success"] is False, got
    assert deleted == []
    restore()
    assert set(palace.rows(did)) == set(chunks(7))


@pytest.mark.parametrize("size,rows", [(1600, chunks(4)), (10_000, {"": None})])
def test_a_failed_delete_is_a_failed_add_and_the_next_one_finishes(palace, size, rows):
    did = palace.add(size=800)["drawer_id"]

    def refuses(_real, **_kw):
        raise RuntimeError("delete refused")

    restore = palace.wrap(delete=refuses)
    assert palace.add(size=size)["success"] is False
    restore()
    again = palace.add(size=size)
    assert again["success"] is True and again.get("reason") != "already_exists"
    assert palace.rows(did) == rows
    assert palace.text(did) == WORDS


def test_a_chunk_row_without_its_parent_key_is_not_a_stored_drawer(palace):
    did = palace.add(size=800)["drawer_id"]
    got = palace.col.get(ids=[f"{did}_chunk_000000"], include=["documents", "metadatas"])
    palace.col.delete(where={"parent_drawer_id": did})
    bare = [{k: v for k, v in m.items() if k != "parent_drawer_id"} for m in got["metadatas"]]
    palace.col.upsert(ids=got["ids"], documents=got["documents"], metadatas=bare)
    assert palace.add(size=10_000).get("reason") != "already_exists"
    assert palace.text(did) == WORDS and palace.rows(did) == {"": None}


@pytest.mark.parametrize("text", ["a short line about nothing", WORDS])
def test_new_text_costs_no_group_lookup(palace, text):
    asked = []

    def get(real, *a, **kw):
        if "parent_drawer_id" in str(kw.get("where")):
            asked.append(kw["where"])
        return real(*a, **kw)

    palace.wrap(get=get)
    assert palace.add(text, size=800)["success"] is True
    assert asked == []


EDITED = " ".join(f"edited{i}" for i in range(900))


@pytest.mark.parametrize(
    "text,size", [("a short line about nothing", 800), (WORDS, 800), (WORDS, 1600)]
)
def test_adding_the_first_text_again_never_touches_an_edited_drawer(palace, text, size):
    """update_drawer gives a drawer new text and keeps its id: the rows are then the edit's only copy."""
    from mempalace.mcp_server import tool_update_drawer

    did = palace.add(text, size=800)["drawer_id"]
    assert tool_update_drawer(did, content=EDITED)["success"] is True
    rows = palace.rows(did)
    again = palace.add(text, size=size)
    assert palace.text(did) == EDITED
    assert palace.rows(did) == rows
    assert again.get("reason") == "already_exists"


def test_an_old_row_that_holds_a_placeholder_is_still_an_old_row(palace):
    token = "gh" + "p_" + "Fake0Token1" * 3 + "abc"
    text = " ".join(f"word{i} {token}" if i % 100 == 50 else f"word{i}" for i in range(700))
    did = palace.add(text, size=800)["drawer_id"]
    assert "[redacted github" in palace.text(did) and token not in palace.text(did)
    again = palace.add(text, size=1600)
    assert again.get("reason") != "already_exists"
    assert palace.rows(did) == chunks(again["chunks"])


def edited(palace, text, stamped):
    """A drawer added as WORDS, then given ``text``, in a row count WORDS never has at 1600."""
    did = palace.add(size=800)["drawer_id"]
    palace.update(did, stamped, content=text)
    assert len(palace.rows(did)) != 4, (
        "4 rows would be taken for the new layout before the text is read"
    )
    return did


STAMPED = pytest.mark.parametrize("stamped", [True, False], ids=["stamped", "unstamped"])


@STAMPED
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(words(200, 700), id="head-cut"),
        pytest.param(words(0, 500), id="tail-cut"),
        # Starts and ends as WORDS does, and every run of words is in it: only the order differs.
        pytest.param(
            " [redacted custom] ".join(
                [words(0, 100), words(400, 600), words(100, 300), words(600, 700)]
            ),
            id="moved",
        ),
    ],
)
def test_an_edit_made_of_the_first_texts_own_words_is_an_edit(palace, text, stamped):
    did = edited(palace, text, stamped)
    assert palace.add(size=1600).get("reason") == "already_exists"
    assert palace.text(did) == text


def test_a_row_that_cannot_be_read_is_never_taken_for_a_copy(palace):
    did = palace.add(size=800)["drawer_id"]

    def loses_one(real, *a, **kw):
        if "documents" in (kw.get("include") or []) and len(kw.get("ids") or []) > 1:
            kw["ids"] = kw["ids"][:-1]
        return real(*a, **kw)

    restore = palace.wrap(get=loses_one)
    assert palace.add(size=1600).get("reason") == "already_exists"
    restore()
    assert palace.rows(did) == chunks(7)
    assert palace.text(did) == WORDS


@STAMPED
@pytest.mark.parametrize("span", [(51, 300), (20, 51)], ids=["after", "before"])
def test_an_edit_that_cut_words_beside_a_placeholder_is_an_edit(palace, span, stamped):
    """Oracle r1 M1: the text a placeholder skips could be any length, so the cut read as redacted."""
    did = palace.add(with_token(), size=800)["drawer_id"]
    stored = palace.text(did)
    cut = " ".join(w for w in stored.split(" ") if w not in {f"word{i}" for i in range(*span)})
    palace.update(did, stamped, content=cut)
    rows = palace.rows(did)
    assert "[redacted github" in palace.text(did) and len(rows) != 4
    assert palace.add(with_token(), size=1600).get("reason") == "already_exists"
    assert palace.text(did) == cut and palace.rows(did) == rows


@STAMPED
@pytest.mark.parametrize("span", [(0, 40), (500, 700)], ids=["head-cut", "tail-cut"])
def test_an_edit_that_cut_an_end_of_a_redacted_text_is_an_edit(palace, span, stamped):
    """A whole copy starts and ends where the text does, with a placeholder in it too."""
    did = palace.add(with_token(), size=800)["drawer_id"]
    cut = " ".join(
        w for w in palace.text(did).split(" ") if w not in {f"word{i}" for i in range(*span)}
    )
    palace.update(did, stamped, content=cut)
    rows = palace.rows(did)
    assert "[redacted github" in palace.text(did) and len(rows) not in (1, 4)
    assert palace.add(with_token(), size=1600).get("reason") == "already_exists"
    assert palace.text(did) == cut and palace.rows(did) == rows


def test_an_edit_that_put_a_placeholder_for_a_word_is_an_edit(palace):
    """Its text is what a redaction would have stored: only the update's stamp tells it apart."""
    did = palace.add(size=800)["drawer_id"]
    palace.update(did, content=WORDS.replace("word300 ", "[redacted custom] "))
    edit = palace.text(did)
    assert palace.add(size=10_000).get("reason") == "already_exists"
    assert palace.text(did) == edit and "" not in palace.rows(did)


def test_new_tags_on_a_split_drawer_are_not_reset_by_a_replay(palace):
    did = palace.add(size=800)["drawer_id"]
    palace.update(did, tags=["kept"])
    metas = palace.col.get(where={"parent_drawer_id": did}, include=["metadatas"])["metadatas"]
    assert palace.add(size=1600).get("reason") == "already_exists"
    after = palace.col.get(where={"parent_drawer_id": did}, include=["metadatas"])["metadatas"]
    assert len(metas) == 7 and after == metas


@STAMPED
def test_a_shorter_run_of_the_same_letters_is_an_edit(palace, stamped):
    """CodeRabbit 5066362925: it starts and ends as the first text does, with no placeholder in it."""
    did = palace.add("a" * 9, size=4)["drawer_id"]
    palace.update(did, stamped, content="a" * 8)
    assert palace.add("a" * 9, size=4).get("reason") == "already_exists"
    assert palace.text(did) == "a" * 8


@STAMPED
def test_an_edited_chunk_of_an_unmarked_layout_is_an_edit(palace, stamped):
    """CodeRabbit 5066362931: every row is still a piece of the first text; together they are not it."""
    did = palace.add(size=800)["drawer_id"]
    got = palace.col.get(where={"parent_drawer_id": did}, include=["documents", "metadatas"])
    palace.col.delete(ids=got["ids"])
    bare = [{k: v for k, v in m.items() if k != "split_total"} for m in got["metadatas"]]
    palace.col.upsert(ids=got["ids"], documents=got["documents"], metadatas=bare)
    palace.update(f"{did}_chunk_000000", stamped, content="word0")
    before = palace.text(did)
    assert before.startswith("word0") and before != WORDS
    assert palace.add(size=1600).get("reason") == "already_exists"
    assert palace.text(did) == before and len(palace.rows(did)) == 7


SIZES = pytest.mark.parametrize("size", [10_000, 1600, 800], ids=["one-row", "split", "same-split"])


@SIZES
@STAMPED
def test_an_edited_one_row_drawer_with_old_chunks_beside_it_is_an_edit(palace, stamped, size):
    """CodeRabbit 5066362938: a failed delete leaves both; the row is the drawer, and it was edited since."""
    did = palace.unfinished()
    palace.update(did, stamped, content="a short edit")
    rows = palace.rows(did)
    assert palace.text(did) == "a short edit" and len(rows) == 8
    assert palace.add(size=size).get("reason") == "already_exists"
    assert palace.text(did) == "a short edit" and palace.rows(did) == rows


@SIZES
@pytest.mark.parametrize("gone", [(), (0,), (0, 1, 2, 3, 4)], ids=["all", "no-first", "past-all"])
def test_chunks_beside_the_one_row_go_with_the_next_add(palace, size, gone):
    """Oracle's A4: the row is the text, whatever is left of the old layout and whatever the size is now."""
    did = palace.unfinished()
    if gone:
        palace.col.delete(ids=[f"{did}_chunk_{i:06d}" for i in gone])
    again = palace.add(size=size)
    assert again["success"] is True and again.get("reason") != "already_exists", again
    assert again["drawer_id"] == did and again["chunks"] == 1
    assert palace.rows(did) == {"": None} and palace.text(did) == WORDS
    assert palace.add(size=size).get("reason") == "already_exists"


@SIZES
def test_an_edited_chunk_beside_the_one_row_is_kept(palace, size):
    """The chunks make no whole and the cut one is still a piece of the text: only its stamp tells."""
    did = palace.unfinished()
    palace.col.delete(ids=[f"{did}_chunk_000000"])
    chunk = f"{did}_chunk_000003"
    text = palace.col.get(ids=[chunk], include=["documents"])["documents"][0]
    palace.update(chunk, content=text[: text.index(" ", 200)])
    before = palace.col.get(include=["documents"])
    assert palace.add(size=size).get("reason") == "already_exists"
    assert palace.col.get(include=["documents"])["documents"] == before["documents"]


@SIZES
def test_chunks_beside_the_one_row_are_deleted_only_as_they_were_read(palace, size):
    did = palace.unfinished()
    ran = palace.just_before_the_delete(lambda: palace.rewrite(did, 800))
    assert palace.add(size=size)["success"] is True and ran
    assert set(palace.rows(did)) == {"", *chunks(7)}


@SIZES
def test_a_failed_delete_beside_the_one_row_is_a_failed_add(palace, size):
    did = palace.unfinished()

    def refuses(_real, **_kw):
        raise RuntimeError("delete refused")

    restore = palace.wrap(delete=refuses)
    assert palace.add(size=size)["success"] is False
    restore()
    assert set(palace.rows(did)) == {"", *chunks(7)}


def test_rows_that_carry_no_stamp_are_told_by_their_text(palace):
    """Rows from before ``last_modified``: a copy is still a copy. The read hides the key Chroma fills in."""
    did = palace.add(size=800)["drawer_id"]
    hidden = []

    def get(real, *a, **kw):
        got = real(*a, **kw)
        for meta in got["metadatas"] or []:
            hidden.append((meta or {}).pop("last_modified", None))
        return got

    restore = palace.wrap(get=get)
    again = palace.add(size=1600)
    restore()
    assert any(hidden) and again.get("reason") != "already_exists"
    assert palace.rows(did) == chunks(4) and palace.text(did) == WORDS


def test_a_redacted_secret_that_held_a_blank_keeps_the_old_layout(palace):
    """The stated cost of the rule above: the gap has a blank, so the old rows read as an edit and stay."""
    import mempalace.chunk_split as cs

    before = cs.redact
    text = WORDS.replace("word300 word301", "two words")
    palace.monkeypatch.setattr(
        cs, "redact", lambda t: before(t).replace("two words", "[redacted custom]")
    )
    did = palace.add(text, size=800)["drawer_id"]
    rows = palace.rows(did)
    assert "[redacted custom]" in palace.text(did) and len(rows) == 7
    assert palace.add(text, size=1600).get("reason") == "already_exists"
    assert palace.rows(did) == rows


def test_a_row_of_the_group_under_a_foreign_id_is_spared(palace):
    """Oracle r1 G4: only ``<drawer_id>_chunk_`` rows are this layout's to delete."""
    did = palace.add(size=800)["drawer_id"]
    got = palace.col.get(ids=[f"{did}_chunk_000006"], include=["documents", "metadatas"])
    palace.col.upsert(ids=["foreign_row"], documents=got["documents"], metadatas=got["metadatas"])
    again = palace.add(size=1600)
    assert again["success"] is True and again.get("reason") != "already_exists"
    assert palace.rows(did) == chunks(4)
    kept = palace.col.get(ids=["foreign_row"], include=["documents"])
    assert kept["documents"] == got["documents"]


def test_a_legacy_oversized_row_is_the_drawer_and_the_chunks_beside_it_go(palace):
    """Oracle r1 G11: a row under drawer_id is the drawer, however many chunk rows lie beside it."""
    did = palace.add(size=800)["drawer_id"]
    got = palace.col.get(ids=[f"{did}_chunk_000000"], include=["metadatas"])
    meta = {
        k: v
        for k, v in got["metadatas"][0].items()
        if k not in ("parent_drawer_id", "split_total", "chunk_index")
    }
    palace.col.upsert(ids=[did], documents=[WORDS], metadatas=[meta])
    assert len(palace.rows(did)) == 8
    again = palace.add(size=1600)
    assert again["success"] is True and again["chunks"] == 1
    assert palace.rows(did) == {"": None} and palace.text(did) == WORDS
    assert palace.add(size=1600).get("reason") == "already_exists"
    assert palace.rows(did) == {"": None}


def test_one_row_that_holds_other_text_is_not_a_landed_write(palace):
    """The one-row write is read back by its text, as the chunk rows are, before any chunk is deleted."""
    did = palace.add(size=800)["drawer_id"]

    def garbles(real, *, ids, documents, metadatas):
        real(ids=ids, documents=["other text"], metadatas=metadatas)

    restore = palace.wrap(upsert=garbles)
    assert palace.add(size=10_000)["success"] is False
    restore()
    assert set(chunks(7)) <= set(palace.rows(did))


def test_rows_a_second_add_wrote_before_the_delete_are_kept(palace):
    """Oracle r1 L1: the other add stored its whole 7-row layout after this one's read-back."""
    did = palace.add(size=800)["drawer_id"]
    ran = palace.just_before_the_delete(lambda: palace.rewrite(did, 800))
    assert palace.add(size=1600)["success"] is True and ran
    assert palace.rows(did) == chunks(7)
    assert palace.text(did) == WORDS


def test_rows_an_update_wrote_before_the_delete_are_kept(palace):
    did = palace.add(size=800)["drawer_id"]
    ran = palace.just_before_the_delete(lambda: palace.update(did, content=EDITED))
    assert palace.add(size=1600)["success"] is True and ran
    assert palace.text(did) == EDITED


def test_only_the_rows_still_as_they_were_read_go_on_a_backend_whose_delete_ignores_where(palace):
    """A plugin backend's delete may drop the condition: the re-read alone must spare new rows."""
    did = palace.add(size=800)["drawer_id"]
    raced = []

    def get(real, *a, **kw):
        if kw.get("ids") and kw.get("where") and not raced:
            raced.append(kw)
            restore()
            palace.rewrite(did, 800)
        return real(*a, **kw)

    restore = palace.wrap(get=get)
    assert palace.add(size=1600)["success"] is True and raced
    assert palace.rows(did) == chunks(7) and palace.text(did) == WORDS


def test_a_chunk_encoding_repair_changed_in_a_torn_group_is_kept(palace, tmp_path):
    """The text holds one passage clean and as mojibake, so a repaired chunk is also a piece of the first
    text. The rows of a torn group are judged one by one: only the stamp tells that chunk from an old copy."""
    from mempalace.encoding_repair import repair_collection

    clean = " ".join(f"café{i}" for i in range(260))
    # Clean twice: the chunk across the seam repairs to words that follow each other in the clean half too.
    text = " ".join([clean, clean, clean.replace("é", "Ã©")])
    did = palace.add(text, size=800)["drawer_id"]
    changed = []
    report = repair_collection(
        palace.col,
        apply=True,
        backup_path=tmp_path / "backup.jsonl",
        on_change=lambda rid, _before, after: changed.append((rid, after)),
    )
    assert report["updated"] == len(changed) > 1
    assert all(after in text for _rid, after in changed), "each repaired chunk must read as a copy"
    assert f"{did}_chunk_000001" not in dict(changed)

    palace.col.delete(ids=[f"{did}_chunk_000001"])
    stored = palace.col.get(include=["documents"])
    assert palace.add(text, size=800).get("reason") == "already_exists"
    after = palace.col.get(include=["documents"])
    assert dict(zip(after["ids"], after["documents"])) == dict(
        zip(stored["ids"], stored["documents"])
    )


def test_a_torn_group_heals_after_the_repair_was_restored(palace, tmp_path):
    """A restore puts the first text back, so its rows are old copies again: the next add brings a lost chunk back."""
    from mempalace.encoding_repair import repair_collection, restore_collection

    text = " ".join(f"cafÃ©{i}" for i in range(400))
    did = palace.add(text, size=800)["drawer_id"]
    whole = palace.rows(did)
    backup = tmp_path / "backup.jsonl"
    assert repair_collection(palace.col, apply=True, backup_path=backup)["updated"] == len(whole)
    assert restore_collection(palace.col, backup)["restored"] == len(whole)
    assert palace.text(did) == text

    palace.col.delete(ids=[f"{did}_chunk_000001"])
    again = palace.add(text, size=800)
    assert again["success"] is True and again.get("reason") is None
    assert palace.rows(did) == whole
    assert palace.text(did) == text
