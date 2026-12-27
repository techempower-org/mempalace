"""A re-add that stores fewer rows leaves none of the old layout behind (CodeRabbit 6518626674 on #730).

A drawer's id comes from its text, not from how the text was split. The split changes with ``chunk_size`` and with the
redaction rules, so the same text can come back under the same id in fewer rows. ``add_drawer`` wrote the new rows
over the first old ones and left the rest: ``get_drawer`` then returned the text with an old tail repeated after it,
and the next replay called that ``already_exists``.

Throwaway palaces and made-up text only.
"""

import pytest
from _mcp_server_helpers import _get_collection, _patch_mcp_server

WORDS = " ".join(f"word{i}" for i in range(700))  # 5489 characters: 7 rows at 800, 4 at 1600


@pytest.fixture
def palace(monkeypatch, config, palace_path, kg):
    _patch_mcp_server(monkeypatch, config, kg)
    _client, col = _get_collection(palace_path, create=True)
    del _client
    return Palace(monkeypatch, config, col)


class Palace:
    def __init__(self, monkeypatch, config, col):
        self.monkeypatch, self.config, self.col = monkeypatch, config, col

    def add(self, text=WORDS, size=None):
        from mempalace.mcp_server import tool_add_drawer

        if size is not None:
            self.monkeypatch.setattr(type(self.config), "chunk_size", property(lambda _s: size))
        return tool_add_drawer(wing="w", room="r", content=text)

    def rows(self, drawer_id):
        """{id suffix: split_total} of every physical row of the drawer."""
        got = self.col.get(include=["metadatas"])
        return {
            i[len(drawer_id) :]: (m or {}).get("split_total")
            for i, m in zip(got["ids"], got["metadatas"])
            if i.startswith(drawer_id)
        }

    @staticmethod
    def text(drawer_id):
        from mempalace.mcp_server import tool_get_drawer

        return tool_get_drawer(drawer_id)["content"]

    def wrap(self, **methods):
        """Replace methods of the collection the tool sees; each gets the real method first."""
        from mempalace import mcp_server

        real = mcp_server._get_collection

        class Wrapped:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                inner = getattr(self._inner, name)
                if name not in methods:
                    return inner
                return lambda *a, **kw: methods[name](inner, *a, **kw)

        self.monkeypatch.setattr(
            mcp_server, "_get_collection", lambda *a, **kw: Wrapped(real(*a, **kw))
        )
        return lambda: self.monkeypatch.setattr(mcp_server, "_get_collection", real)


def chunks(n):
    return {f"_chunk_{i:06d}": n for i in range(n)}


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


def edited(palace, text):
    """A drawer added as WORDS, then given ``text``, in a row count WORDS never has at 1600."""
    from mempalace.mcp_server import tool_update_drawer

    did = palace.add(size=800)["drawer_id"]
    assert tool_update_drawer(did, content=text)["success"] is True
    assert len(palace.rows(did)) != 4, (
        "4 rows would be taken for the new layout before the text is read"
    )
    return did


def words(*span):
    return " ".join(f"word{i}" for i in range(*span))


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
def test_an_edit_made_of_the_first_texts_own_words_is_an_edit(palace, text):
    did = edited(palace, text)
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
