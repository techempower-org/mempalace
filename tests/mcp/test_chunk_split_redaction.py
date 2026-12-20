"""A secret that straddles a chunk boundary is redacted whole, never judged in pieces (#667).

Redaction runs at the backend write, once per stored document. When a drawer above
``chunk_size`` is split first, a secret across the split reaches the redactor as two
fragments, and each can be too short for its rule: the stored chunks then carry the secret.

The token below is built at run time from random characters in the shape of a GitHub token,
so no secret-shaped literal sits in the repository.
"""

import secrets
import string

from _mcp_server_helpers import (
    _get_collection,
    _patch_mcp_server,
)


def _fake_token() -> str:
    alphabet = string.ascii_letters + string.digits
    body = "".join(secrets.choice(alphabet) for _ in range(36))
    return "ghp_" + body


def _straddling(chunk_size: int, token: str, cut: int = 18, spaced: bool = False) -> str:
    """A few chunks of text with ``token`` across the first split, ``cut`` characters before it.

    By default the text near the token has no whitespace (a CSV line, a log field, a URL query),
    so no word boundary can move the cut off the token: only redacting before the split keeps it
    whole. ``spaced=True`` is prose, where the cut can also land on a space."""
    sep = " " if spaced else ","
    lead = sep.join(["alpha", "beta", "gamma", "delta"] * 200)[: chunk_size - cut - 1] + sep
    tail = sep + sep.join(["epsilon", "zeta", "eta", "theta"] * 200)[: chunk_size + 200]
    return lead + token + tail


def _stored_text(palace_path, parent_id: str) -> str:
    _client, col = _get_collection(palace_path)
    del _client
    got = col.get(where={"parent_drawer_id": parent_id})
    ordered = sorted(zip(got["metadatas"], got["documents"]), key=lambda p: p[0]["chunk_index"])
    return "".join(doc for _meta, doc in ordered)


def _leaked(stored: str, token: str, n: int = 8) -> list:
    """Every ``n``-character run of the token's random body that survives in ``stored``."""
    body = token[4:]
    return [body[i : i + n] for i in range(len(body) - n + 1) if body[i : i + n] in stored]


class TestChunkSplitRedaction:
    def test_add_drawer_redacts_a_token_across_the_split(
        self, monkeypatch, config, palace_path, kg
    ):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer

        token = _fake_token()
        content = _straddling(config.chunk_size, token)
        result = tool_add_drawer(wing="w", room="r", content=content)
        assert result["success"] is True and result["chunks"] > 1

        stored = _stored_text(palace_path, result["drawer_id"])
        assert _leaked(stored, token) == [], "a run of the token's body was stored"
        assert "[redacted github" in stored

    def test_update_drawer_redacts_a_token_across_the_split(
        self, monkeypatch, config, palace_path, seeded_collection, kg
    ):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_update_drawer

        token = _fake_token()
        content = _straddling(config.chunk_size, token)
        result = tool_update_drawer("drawer_proj_backend_aaa", content=content)
        assert result["success"] is True and result["chunks"] > 1

        stored = _stored_text(palace_path, "drawer_proj_backend_aaa")
        assert _leaked(stored, token) == [], "a run of the token's body was stored"
        assert "[redacted github" in stored

    def test_the_cut_point_does_not_matter(self, monkeypatch, config, palace_path, kg):
        """Every split position inside the token, not one lucky cut."""
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer

        failures = []
        for spaced in (False, True):
            for cut in range(1, 40):
                token = _fake_token()
                content = _straddling(config.chunk_size, token, cut=cut, spaced=spaced)
                result = tool_add_drawer(wing="w", room=f"r{cut}{spaced}", content=content)
                stored = _stored_text(palace_path, result["drawer_id"])
                if _leaked(stored, token):
                    failures.append((cut, spaced))
        assert failures == [], f"the token's body survived at cuts {failures}"

    def test_diary_write_redacts_a_token_across_the_split(
        self, monkeypatch, config, palace_path, kg
    ):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_diary_write

        token = _fake_token()
        written = tool_diary_write(
            agent_name="TestAgent", entry=_straddling(config.chunk_size, token), topic="general"
        )
        assert written["success"] is True and written["chunks"] > 1

        stored = _stored_text(palace_path, written["entry_id"])
        assert _leaked(stored, token) == [], "a run of the token's body was stored"
        assert "[redacted github" in stored

    def test_a_readd_of_content_stored_in_the_old_layout_is_already_there(
        self, monkeypatch, config, palace_path, kg
    ):
        """Chunks used to be cut at fixed offsets. Content stored that way, added again, must not
        be written a second time under the new cut: the old layout's last chunk id is probed."""
        _patch_mcp_server(monkeypatch, config, kg)
        _client, col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer, tool_delete_drawer

        from mempalace.chunk_split import legacy_chunk_count, storage_chunks

        # Seven-character words: the fixed cut falls inside a word, so every cut moves back and
        # the new layout needs one chunk more than the old one did.
        content = ("abcdef " * config.chunk_size)[: 2 * config.chunk_size]
        assert len(storage_chunks(content, config.chunk_size)) != legacy_chunk_count(
            content, config.chunk_size
        ), "the layouts must differ, or this test cannot see the old-layout probe"
        first = tool_add_drawer(wing="w", room="r", content=content)
        assert first["success"] is True and first["chunks"] > 1
        drawer_id = first["drawer_id"]
        assert tool_delete_drawer(drawer_id)["success"] is True

        size = config.chunk_size
        old = [content[i : i + size] for i in range(0, len(content), size)]
        _client2, col = _get_collection(palace_path)
        del _client2
        col.upsert(
            ids=[f"{drawer_id}_chunk_{i:06d}" for i in range(len(old))],
            documents=old,
            metadatas=[
                {"wing": "w", "room": "r", "chunk_index": i, "parent_drawer_id": drawer_id}
                for i in range(len(old))
            ],
        )
        again = tool_add_drawer(wing="w", room="r", content=content)
        assert again.get("reason") == "already_exists"


class TestStorageChunks:
    def test_the_pieces_join_to_the_redacted_text(self):
        from mempalace.chunk_split import storage_chunks
        from mempalace.redact import redact

        token = _fake_token()
        text = _straddling(800, token)
        pieces = storage_chunks(text, 800)
        assert "".join(pieces) == redact(text)
        assert token not in "".join(pieces)

    def test_a_cut_lands_on_whitespace_when_there_is_some_near(self):
        from mempalace.chunk_split import storage_chunks

        text = " ".join(f"word{i:04d}" for i in range(600))
        pieces = storage_chunks(text, 800)
        assert len(pieces) > 1
        for piece, after in zip(pieces, pieces[1:]):
            assert len(piece) <= 800
            assert piece[-1].isspace() or after[0].isspace(), (
                f"a cut inside a word: ...{piece[-8:]!r} | {after[:8]!r}..."
            )

    def test_a_cut_never_lands_inside_a_placeholder(self):
        from mempalace.chunk_split import storage_chunks
        from mempalace.redact import _PLACEHOLDER_RX

        for cut in range(1, 45):
            pieces = storage_chunks(_straddling(800, _fake_token(), cut=cut), 800)
            whole = "".join(pieces)
            found = len(_PLACEHOLDER_RX.findall(whole))
            assert found >= 1
            assert sum(len(_PLACEHOLDER_RX.findall(p)) for p in pieces) == found, f"cut {cut}"

    def test_a_run_with_no_whitespace_is_still_cut_at_chunk_size(self):
        from mempalace.chunk_split import storage_chunks

        pieces = storage_chunks("X" * 10000, 800)
        assert [len(p) for p in pieces] == [800] * 12 + [400]

    def test_empty_text_is_one_empty_chunk(self):
        from mempalace.chunk_split import storage_chunks

        assert storage_chunks("", 800) == [""]


def _placeholder() -> str:
    """One real placeholder, as the redactor writes it for a fresh fake token."""
    from mempalace.redact import _PLACEHOLDER_RX, redact

    got = redact(_fake_token())
    assert _PLACEHOLDER_RX.fullmatch(got), got
    return got


def _assert_whole_placeholders(pieces: list, text: str) -> None:
    """The pieces join to the redacted text, and every placeholder in it lies inside one piece."""
    from mempalace.redact import _PLACEHOLDER_RX, redact

    whole = "".join(pieces)
    assert whole == redact(text)
    bounds, at = [], 0
    for p in pieces:
        bounds.append((at, at + len(p)))
        at += len(p)
    for m in _PLACEHOLDER_RX.finditer(whole):
        assert any(a <= m.start() and m.end() <= b for a, b in bounds), (
            f"placeholder {m.span()} cut across pieces {[len(p) for p in pieces]}"
        )


class TestSmallChunks:
    """xreview r1: a chunk smaller than a placeholder still never cuts it (#667)."""

    def test_chunk_size_one_with_a_placeholder_at_the_start(self):
        from mempalace.chunk_split import storage_chunks

        ph = _placeholder()
        for text in (ph + " tail words here", ph, ph + ph + "x", "ab" + ph + "cd", ph + "\n" + ph):
            _assert_whole_placeholders(storage_chunks(text, 1), text)

    def test_a_chunk_under_half_the_placeholder(self):
        from mempalace.chunk_split import storage_chunks

        ph = _placeholder()
        for size in range(1, len(ph) // 2):
            for text in (ph + " after", "x" + ph + " after", "before " + ph, ph + "," + ph + ",z"):
                _assert_whole_placeholders(storage_chunks(text, size), text)

    def test_every_size_up_to_past_the_placeholder(self):
        from mempalace.chunk_split import storage_chunks

        ph = _placeholder()
        text = ph + " one two " + ph + "three" + ph
        for size in range(1, 3 * len(ph)):
            _assert_whole_placeholders(storage_chunks(text, size), text)


def _rows(palace_path, drawer_id: str):
    """Every stored row of the drawer, by id: the single row and every chunk row."""
    _client, col = _get_collection(palace_path)
    del _client
    got = col.get(where={"parent_drawer_id": drawer_id})
    single = col.get(ids=[drawer_id])
    rows = dict(zip(got["ids"], got["documents"]))
    rows.update(zip(single["ids"], single["documents"]))
    return rows


class TestUpdateLayouts:
    """xreview r1: update_drawer rebuilds the whole layout, with no row left over (#667)."""

    def _expected(self, drawer_id: str, content: str, size: int) -> dict:
        from mempalace.chunk_split import storage_chunks

        docs = storage_chunks(content, size)
        return {f"{drawer_id}_chunk_{i:06d}": d for i, d in enumerate(docs)}

    def test_single_row_grows_into_chunks_then_shrinks(
        self, monkeypatch, config, palace_path, seeded_collection, kg
    ):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_update_drawer

        size, did = config.chunk_size, "drawer_proj_backend_aaa"
        assert set(_rows(palace_path, did)) == {did}, "the seed is one row"

        grown = ("alpha beta gamma " * size)[: 4 * size + 17]
        assert tool_update_drawer(did, content=grown)["success"] is True
        rows = _rows(palace_path, did)
        assert rows == self._expected(did, grown, size)
        assert len(rows) >= 4 and did not in rows, "the single row is gone"

        smaller = grown[: 2 * size - 5]
        assert tool_update_drawer(did, content=smaller)["success"] is True
        assert _rows(palace_path, did) == self._expected(did, smaller, size)

        bigger = ("delta epsilon " * size)[: 6 * size]
        assert tool_update_drawer(did, content=bigger)["success"] is True
        assert _rows(palace_path, did) == self._expected(did, bigger, size)

    def test_chunked_shrinks_to_one_chunk_row(
        self, monkeypatch, config, palace_path, seeded_collection, kg
    ):
        """A chunked drawer stays chunked: short content becomes one chunk row, never a second
        layout beside the old one."""
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_update_drawer

        size, did = config.chunk_size, "drawer_proj_backend_aaa"
        assert tool_update_drawer(did, content="word " * size)["success"] is True
        assert len(_rows(palace_path, did)) > 1
        short = "a short note now"
        assert tool_update_drawer(did, content=short)["success"] is True
        assert _rows(palace_path, did) == {f"{did}_chunk_000000": short}

    def test_a_secret_survives_no_layout_change(
        self, monkeypatch, config, palace_path, seeded_collection, kg
    ):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_update_drawer

        size, did = config.chunk_size, "drawer_proj_backend_aaa"
        for n in (1, 3, 2, 5, 1):
            token = _fake_token()
            content = _straddling(size, token)[: n * size] if n > 1 else "note " + token
            assert tool_update_drawer(did, content=content)["success"] is True
            stored = "".join(_rows(palace_path, did).values())
            assert _leaked(stored, token) == [], f"a run of the token's body was stored at {n}"


class TestAddIdempotencyIsComplete:
    """xreview r1: a probe hit is not a whole write. When the new layout has more chunks, the old
    layout's last id is an interior row of the new one, so it alone cannot mean already_exists."""

    def _content(self, size: int) -> str:
        return ("abcdef " * size)[: 2 * size]

    def test_an_interior_row_alone_is_not_already_there(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.chunk_split import legacy_chunk_count, storage_chunks
        from mempalace.mcp_server import tool_add_drawer, tool_delete_drawer

        size = config.chunk_size
        content = self._content(size)
        new, old = storage_chunks(content, size), legacy_chunk_count(content, size)
        assert len(new) > old, "the new layout must be longer, or the old last id is not interior"
        first = tool_add_drawer(wing="w", room="r", content=content)
        did = first["drawer_id"]
        # A torn new-layout write: only the row at the old layout's last index landed. That row,
        # exactly as the write stored it, is kept; every other row goes.
        i = old - 1
        torn_id = f"{did}_chunk_{i:06d}"
        _client2, col = _get_collection(palace_path)
        del _client2
        kept = col.get(ids=[torn_id], include=["documents", "metadatas"])
        assert kept["ids"] == [torn_id]
        assert tool_delete_drawer(did)["success"] is True
        col.upsert(ids=[torn_id], documents=kept["documents"], metadatas=kept["metadatas"])
        assert set(_rows(palace_path, did)) == {torn_id}
        again = tool_add_drawer(wing="w", room="r", content=content)
        assert again.get("reason") != "already_exists", "a torn write was taken for a whole one"
        assert again["success"] is True, again
        assert _rows(palace_path, did) == {f"{did}_chunk_{j:06d}": d for j, d in enumerate(new)}

    def test_a_whole_new_layout_is_already_there(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer

        content = self._content(config.chunk_size)
        assert tool_add_drawer(wing="w", room="r", content=content)["success"] is True
        assert (
            tool_add_drawer(wing="w", room="r", content=content).get("reason") == "already_exists"
        )


class TestPatternsUnavailable:
    """CodeRabbit on #741: the whole-text redaction now runs before the write. Patterns that cannot load
    fail each writer's call as its write would, with nothing stored; they never raise out of the tool."""

    def _broken(self, monkeypatch):
        from mempalace import chunk_split
        from mempalace.redact import SecretPatternsUnavailable

        def boom(_text):
            raise SecretPatternsUnavailable("patterns could not load")

        monkeypatch.setattr(chunk_split, "redact", boom)

    def test_add_drawer(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer

        self._broken(monkeypatch)
        got = tool_add_drawer(wing="w", room="r", content="word " * config.chunk_size)
        assert got["success"] is False and "error" in got
        assert col.count() == 0

    def test_update_drawer(self, monkeypatch, config, palace_path, seeded_collection, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_update_drawer

        before = _rows(palace_path, "drawer_proj_backend_aaa")
        self._broken(monkeypatch)
        got = tool_update_drawer("drawer_proj_backend_aaa", content="word " * config.chunk_size)
        assert got["success"] is False
        assert _rows(palace_path, "drawer_proj_backend_aaa") == before

    def test_diary_write(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_diary_write

        self._broken(monkeypatch)
        got = tool_diary_write(
            agent_name="TestAgent", entry="word " * config.chunk_size, topic="general"
        )
        assert got["success"] is False
        assert col.count() == 0


class TestLayoutsThatOverlap:
    """xreview r2, finding 3: ids alone cannot tell overlapping layouts apart. A torn new-layout
    write that kept rows 0..n-1 of n+1 fills every id of the n-row old layout."""

    def test_old_layout_ids_holding_new_layout_rows_are_not_already_there(
        self, monkeypatch, config, palace_path, kg
    ):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.chunk_split import legacy_chunk_count, storage_chunks
        from mempalace.mcp_server import tool_add_drawer, tool_delete_drawer

        size = config.chunk_size
        content = ("abcdef " * size)[: 2 * size]
        new, old = storage_chunks(content, size), legacy_chunk_count(content, size)
        assert len(new) > old, "the new layout must be longer than the old one"
        first = tool_add_drawer(wing="w", room="r", content=content)
        did = first["drawer_id"]
        # Keep every old-layout id, each holding the row the new-layout write stored there, and
        # drop the new layout's tail: the shape of a torn new write.
        keep = [f"{did}_chunk_{i:06d}" for i in range(old)]
        _client2, col = _get_collection(palace_path)
        del _client2
        kept = col.get(ids=keep, include=["documents", "metadatas"])
        assert sorted(kept["ids"]) == keep
        assert tool_delete_drawer(did)["success"] is True
        col.upsert(ids=kept["ids"], documents=kept["documents"], metadatas=kept["metadatas"])
        assert set(_rows(palace_path, did)) == set(keep)
        again = tool_add_drawer(wing="w", room="r", content=content)
        assert again.get("reason") != "already_exists", (
            "a prefix of the new layout passed as the old one"
        )
        assert again["success"] is True, again
        assert _rows(palace_path, did) == {f"{did}_chunk_{j:06d}": d for j, d in enumerate(new)}

    def test_every_new_split_row_records_its_own_total(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer, tool_diary_write, tool_update_drawer

        size = config.chunk_size
        added = tool_add_drawer(wing="w", room="r", content="word " * size)
        diary = tool_diary_write(agent_name="TestAgent", entry="note " * size, topic="general")
        _client2, col = _get_collection(palace_path)
        del _client2
        for parent in (added["drawer_id"], diary["entry_id"]):
            got = col.get(where={"parent_drawer_id": parent}, include=["metadatas"])
            assert got["ids"] and {m["split_total"] for m in got["metadatas"]} == {len(got["ids"])}
        updated = tool_update_drawer(added["drawer_id"], content="other " * (2 * size))
        assert updated["success"] is True
        got = col.get(where={"parent_drawer_id": added["drawer_id"]}, include=["metadatas"])
        assert len(got["ids"]) == updated["chunks"]
        assert {m["split_total"] for m in got["metadatas"]} == {updated["chunks"]}


class _KeepsOnly:
    """A backend whose batched upsert persists only some of the rows it acknowledges."""

    def __init__(self, inner, drop):
        self._inner = inner
        self._drop = drop

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def upsert(self, *, ids, documents, metadatas=None, embeddings=None):
        keep = [i for i, rid in enumerate(ids) if not self._drop(i, len(ids))]
        self._inner.upsert(
            ids=[ids[i] for i in keep],
            documents=[documents[i] for i in keep],
            metadatas=[metadatas[i] for i in keep] if metadatas else None,
        )

    def add(self, *, ids, documents, metadatas=None, embeddings=None):
        keep = [i for i, rid in enumerate(ids) if not self._drop(i, len(ids))]
        self._inner.add(
            ids=[ids[i] for i in keep],
            documents=[documents[i] for i in keep],
            metadatas=[metadatas[i] for i in keep] if metadatas else None,
        )


class TestAWriteMustLandWhole:
    """xreview r2, finding 4: success is reported only when every intended row is readable."""

    def _install(self, monkeypatch, drop):
        from mempalace import mcp_server

        real = mcp_server._get_collection
        monkeypatch.setattr(
            mcp_server, "_get_collection", lambda *a, **kw: _KeepsOnly(real(*a, **kw), drop)
        )

    def test_add_with_the_last_row_landed_and_an_earlier_one_lost(
        self, monkeypatch, config, palace_path, kg
    ):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer

        self._install(monkeypatch, lambda i, n: n > 1 and i == 0)
        got = tool_add_drawer(wing="w", room="r", content="word " * (3 * config.chunk_size))
        assert got["success"] is False and "read back" in got.get("error", ""), got

    def test_update_keeps_the_old_rows_when_the_new_batch_lands_in_part(
        self, monkeypatch, config, palace_path, seeded_collection, kg
    ):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_update_drawer

        before = _rows(palace_path, "drawer_proj_backend_aaa")
        self._install(monkeypatch, lambda i, n: n > 1 and i == 1)
        got = tool_update_drawer(
            "drawer_proj_backend_aaa", content="word " * (3 * config.chunk_size)
        )
        assert got["success"] is False, got
        after = _rows(palace_path, "drawer_proj_backend_aaa")
        for rid, doc in before.items():
            assert after.get(rid) == doc, "an old row was deleted or changed after a partial write"

    def test_update_of_a_chunked_drawer_fails_when_a_reused_row_is_lost(
        self, monkeypatch, config, palace_path, kg
    ):
        """xreview r3, finding 2: a 3-row drawer rewritten as 2 rows reuses ids 0 and 1. With the
        new row 1 dropped, the OLD row 1 still answers to its id, so an id-only check passed and
        the stale delete ran: mixed text reported as success."""
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer, tool_update_drawer

        size = config.chunk_size
        added = tool_add_drawer(wing="w", room="r", content="alpha " * (size * 5 // 12))
        assert added["success"] and added["chunks"] == 3, added
        drawer_id = added["drawer_id"]
        before = _rows(palace_path, drawer_id)
        assert len(before) == 3

        self._install(monkeypatch, lambda i, n: n == 2 and i == 1)
        got = tool_update_drawer(drawer_id, content="bravo " * (size * 3 // 12))
        assert got["success"] is False and "read back" in got.get("error", ""), got
        after = _rows(palace_path, drawer_id)
        assert set(after) == set(before), "a stale row was deleted after a partial update"
        third = f"{drawer_id}_chunk_000002"
        assert after[third] == before[third]

    def test_same_row_count_new_text_fails_when_a_row_is_lost(
        self, monkeypatch, config, palace_path, kg
    ):
        """Same layout size, new text: the old row under the reused id carries the right
        split_total, so only its document shows the write did not land."""
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer, tool_update_drawer

        size = config.chunk_size
        added = tool_add_drawer(wing="w", room="r", content="alpha " * (size * 5 // 12))
        assert added["success"] and added["chunks"] == 3, added
        drawer_id = added["drawer_id"]

        self._install(monkeypatch, lambda i, n: n == 3 and i == 1)
        got = tool_update_drawer(drawer_id, content="bravo " * (size * 5 // 12))
        assert got["success"] is False and "read back" in got.get("error", ""), got

    def test_same_text_shorter_layout_fails_when_a_row_is_lost(
        self, monkeypatch, config, palace_path, kg
    ):
        """New text whose first rows equal the old ones: the old row under the reused id has the
        same document, so only its split_total (3, not 2) shows it is not this write's row."""
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer, tool_update_drawer

        size = config.chunk_size
        old = "alpha " * (size * 5 // 12)
        added = tool_add_drawer(wing="w", room="r", content=old)
        assert added["success"] and added["chunks"] == 3, added
        drawer_id = added["drawer_id"]
        rows = _rows(palace_path, drawer_id)
        first_two = rows[f"{drawer_id}_chunk_000000"] + rows[f"{drawer_id}_chunk_000001"]
        from mempalace.chunk_split import storage_chunks

        assert old.startswith(first_two)
        assert storage_chunks(first_two, size) == [
            rows[f"{drawer_id}_chunk_000000"],
            rows[f"{drawer_id}_chunk_000001"],
        ], "precondition: the new layout's rows are the old first two, text for text"

        self._install(monkeypatch, lambda i, n: n == 2 and i == 1)
        got = tool_update_drawer(drawer_id, content=first_two)
        assert got["success"] is False and "read back" in got.get("error", ""), got

    def test_an_oversized_diary_entry_fails_when_a_row_is_lost(
        self, monkeypatch, config, palace_path, kg
    ):
        """xreview r3, finding 7: the oversized diary add had no read-back."""
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_diary_write

        self._install(monkeypatch, lambda i, n: n > 1 and i == 0)
        got = tool_diary_write(
            agent_name="TestAgent", entry="word " * (3 * config.chunk_size), topic="general"
        )
        assert got["success"] is False, got

    def test_an_oversized_diary_entry_that_lands_whole_succeeds(
        self, monkeypatch, config, palace_path, kg
    ):
        """The control: the same entry with nothing dropped reports success."""
        _patch_mcp_server(monkeypatch, config, kg)
        _client, _col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_diary_write

        self._install(monkeypatch, lambda i, n: False)
        got = tool_diary_write(
            agent_name="TestAgent", entry="word " * (3 * config.chunk_size), topic="general"
        )
        assert got["success"] is True and got["chunks"] > 1, got


class TestBackendRedactorFails:
    """xreview r2, finding 6: the short single-row paths, where the backend write's own redaction
    raises. Each call fails with a response and the stored rows stay as they were."""

    def _broken(self, monkeypatch):
        from mempalace import redact
        from mempalace.redact import SecretPatternsUnavailable

        def boom(_docs):
            raise SecretPatternsUnavailable("patterns could not load")

        monkeypatch.setattr(redact, "redact_documents", boom)

    def test_add_drawer_short(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_add_drawer

        self._broken(monkeypatch)
        got = tool_add_drawer(wing="w", room="r", content="a short drawer")
        assert got["success"] is False and "error" in got
        assert col.count() == 0

    def test_update_drawer_short(self, monkeypatch, config, palace_path, seeded_collection, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_update_drawer

        before = _rows(palace_path, "drawer_proj_backend_aaa")
        self._broken(monkeypatch)
        got = tool_update_drawer("drawer_proj_backend_aaa", content="a short replacement")
        assert got["success"] is False
        assert _rows(palace_path, "drawer_proj_backend_aaa") == before

    def test_diary_write_short(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        _client, col = _get_collection(palace_path, create=True)
        del _client
        from mempalace.mcp_server import tool_diary_write

        self._broken(monkeypatch)
        got = tool_diary_write(agent_name="TestAgent", entry="a short entry", topic="general")
        assert got["success"] is False
        assert col.count() == 0
