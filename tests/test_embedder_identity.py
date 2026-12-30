"""Embedder-identity persistence and three-state enforcement (RFC 001).

A same-dimension model swap (e.g. two 384-d models) silently corrupts
retrieval on the explicit-embedding backends, which have no native model
check. The contract records the model name and refuses a swap on open. These
tests avoid loading any embedding model: the enforcement *check* path needs
only the configured model name (cheap), and persistence is exercised with
``EmbedderIdentity`` objects and explicit vectors.
"""

import json
import os
import warnings
from unittest.mock import MagicMock, patch

import pytest

from mempalace.backends.base import (
    DimensionMismatchError,
    EmbedderIdentity,
    EmbedderIdentityMismatchError,
    EmbedderIdentityUnknownWarning,
    PalaceRef,
    check_embedder_identity,
)


# ---------------------------------------------------------------------------
# Three-state helper
# ---------------------------------------------------------------------------


def test_enforce_embedder_identity_skips_count_on_hnsw_divergence():
    """count() on a diverged HNSW segment can hard-crash the process
    (#1222) -- a try/except cannot save it, since a native crash takes the
    whole process down regardless. _enforce_embedder_identity runs on
    EVERY get_collection() call (the universal chokepoint every tool
    passes through) and must never reach count() when hnsw_capacity_status
    reports divergence (#89)."""
    from mempalace.palace import _enforce_embedder_identity

    collection = MagicMock()
    collection.effective_embedder_identity.side_effect = Exception("not supported")
    collection.get_stored_embedder_identity.return_value = None

    with (
        patch("mempalace.embedding.current_model_name", return_value="minilm"),
        patch(
            "mempalace.backends.chroma.hnsw_capacity_status",
            return_value={"diverged": True, "message": "test divergence"},
        ),
    ):
        _enforce_embedder_identity(collection, "/fake/palace", "mempalace_drawers", create=True)

    collection.count.assert_not_called()


def _no_count(self):
    raise AssertionError("count() loads the whole HNSW segment; read chroma.sqlite3")


@pytest.mark.parametrize("wrapped", [False, True], ids=["bare", "embedding_wrapped"])
def test_chroma_unrecorded_populated_palace_warns_without_count(tmp_path, monkeypatch, wrapped):
    """A legacy palace with drawers and no recorded identity is detected from
    chroma.sqlite3. count() on a fresh client would load every vector under
    the GIL just to learn "not empty". get_collection() hands the check an
    EmbeddingCollection around the Chroma one, so both shapes must take the
    sqlite read."""
    from mempalace.backends.chroma import ChromaCollection
    from mempalace.backends.embedding_wrapper import EmbeddingCollection
    from mempalace.palace import _enforce_embedder_identity

    col = _chroma_collection(tmp_path)
    col.add(ids=["d1"], documents=["a drawer"], embeddings=[[0.1, 0.2, 0.3, 0.4]])
    monkeypatch.setattr(ChromaCollection, "count", _no_count)
    if wrapped:
        col = EmbeddingCollection(col)

    with (
        patch("mempalace.embedding.current_model_name", return_value="minilm"),
        pytest.warns(EmbedderIdentityUnknownWarning),
    ):
        _enforce_embedder_identity(
            col, str(tmp_path), "mempalace_drawers", create=False, repeat_unknown_warning=True
        )


def test_chroma_empty_palace_records_identity_without_count(tmp_path, monkeypatch):
    from mempalace.backends.chroma import ChromaCollection
    from mempalace.palace import _enforce_embedder_identity

    col = _chroma_collection(tmp_path)
    monkeypatch.setattr(ChromaCollection, "count", _no_count)

    with patch("mempalace.embedding.current_model_name", return_value="minilm"):
        _enforce_embedder_identity(
            col, str(tmp_path), "mempalace_drawers", create=True, repeat_unknown_warning=True
        )

    assert col.get_stored_embedder_identity().model_name == "minilm"


def test_sqlite_collection_has_rows(tmp_path):
    from mempalace.backends.chroma import _sqlite_collection_has_rows

    assert _sqlite_collection_has_rows(str(tmp_path / "missing"), "mempalace_drawers") is None
    col = _chroma_collection(tmp_path)
    assert _sqlite_collection_has_rows(str(tmp_path), "mempalace_drawers") is False
    col.add(ids=["d1"], documents=["a drawer"], embeddings=[[0.1, 0.2, 0.3, 0.4]])
    assert _sqlite_collection_has_rows(str(tmp_path), "mempalace_drawers") is True
    assert _sqlite_collection_has_rows(str(tmp_path), "other_collection") is False


def test_unknown_when_nothing_stored():
    assert check_embedder_identity(None, EmbedderIdentity("minilm", 384)) == "unknown"


def test_unknown_when_current_is_nameless():
    stored = EmbedderIdentity("minilm", 384)
    assert check_embedder_identity(stored, EmbedderIdentity("", 384)) == "unknown"
    assert check_embedder_identity(stored, None) == "unknown"


def test_known_match():
    a = EmbedderIdentity("minilm", 384)
    assert check_embedder_identity(a, a) == "known_match"


def test_match_skips_unknown_dimension():
    # dimension 0 means "not probed" and must not be treated as a real conflict.
    assert (
        check_embedder_identity(EmbedderIdentity("minilm", 384), EmbedderIdentity("minilm", 0))
        == "known_match"
    )


def test_model_swap_raises_identity_error():
    with pytest.raises(EmbedderIdentityMismatchError):
        check_embedder_identity(EmbedderIdentity("minilm", 384), EmbedderIdentity("gemma", 384))


def test_dimension_change_raises_dimension_error_first():
    # Width change is physically unusable — checked before the name swap.
    with pytest.raises(DimensionMismatchError):
        check_embedder_identity(EmbedderIdentity("a", 384), EmbedderIdentity("b", 768))


def test_name_mismatch_points_to_a_re_embed_not_set_embedder_force():
    """The vectors differ, so the hint must not suggest relabelling them with
    ``set-embedder --force``; it names the real re-embed commands."""
    with pytest.raises(EmbedderIdentityMismatchError) as excinfo:
        check_embedder_identity(
            EmbedderIdentity("embeddinggemma2", 0), EmbedderIdentity("minilm", 0)
        )
    message = str(excinfo.value)
    assert "set-embedder" not in message
    assert "--force" not in message
    assert "`mempalace repair rebuild-index`" in message
    assert "repair --mode from-sqlite --source" in message


def test_dimension_mismatch_names_the_re_embed_commands():
    with pytest.raises(DimensionMismatchError) as excinfo:
        check_embedder_identity(EmbedderIdentity("a", 384), EmbedderIdentity("b", 768))
    assert "`mempalace repair rebuild-index`" in str(excinfo.value)


def test_force_returns_mismatch_without_raising():
    assert (
        check_embedder_identity(
            EmbedderIdentity("minilm", 384),
            EmbedderIdentity("gemma", 384),
            force_model_swap=True,
        )
        == "known_mismatch"
    )


# ---------------------------------------------------------------------------
# Per-backend persistence roundtrip (no model loads)
# ---------------------------------------------------------------------------


def _sqlite_collection(tmp_path):
    from mempalace.backends.sqlite_exact import SQLiteExactBackend

    backend = SQLiteExactBackend()
    ref = PalaceRef(id=str(tmp_path), local_path=str(tmp_path))
    return backend.get_collection(palace=ref, collection_name="mempalace_drawers", create=True)


def _chroma_collection(tmp_path):
    from mempalace.backends.chroma import ChromaBackend

    backend = ChromaBackend()
    ref = PalaceRef(id=str(tmp_path), local_path=str(tmp_path))
    return backend.get_collection(palace=ref, collection_name="mempalace_drawers", create=True)


def test_sqlite_identity_roundtrip(tmp_path):
    col = _sqlite_collection(tmp_path)
    assert col.get_stored_embedder_identity() is None
    col.add(documents=["x"], ids=["a"], metadatas=[{}], embeddings=[[0.1, 0.2, 0.3, 0.4]])
    col.set_embedder_identity(EmbedderIdentity("minilm", 4))
    got = col.get_stored_embedder_identity()
    assert got is not None and got.model_name == "minilm" and got.dimension == 4


def test_sqlite_set_identity_ignores_nameless(tmp_path):
    col = _sqlite_collection(tmp_path)
    col.add(documents=["x"], ids=["a"], metadatas=[{}], embeddings=[[0.1, 0.2, 0.3, 0.4]])
    col.set_embedder_identity(EmbedderIdentity("", 4))
    assert col.get_stored_embedder_identity() is None


def test_chroma_identity_roundtrip_via_sidecar(tmp_path):
    col = _chroma_collection(tmp_path)
    assert col.get_stored_embedder_identity() is None
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    got = col.get_stored_embedder_identity()
    assert got is not None and got.model_name == "minilm" and got.dimension == 384
    assert os.path.isfile(os.path.join(str(tmp_path), "mempalace_embedder.json"))


def test_pgvector_identity_survives_marker_rewrite(tmp_path):
    # Identity lives in a sidecar, separate from the mismatch marker, so a
    # marker rebuild (which happens on every write) must not affect it.
    from mempalace.backends.pgvector import PgVectorBackend, _PgVectorConfig

    backend = PgVectorBackend()
    cfg = _PgVectorConfig(dsn="postgresql://example", namespace=None)
    ref = PalaceRef(id=str(tmp_path), local_path=str(tmp_path))
    # No marker needed to record identity — the sidecar is unguarded.
    backend._set_embedder_identity(ref, "mempalace_drawers", EmbedderIdentity("minilm", 384))
    backend._write_marker(ref, cfg)
    got = backend._get_embedder_identity(ref, "mempalace_drawers")
    assert got is not None and got.model_name == "minilm" and got.dimension == 384


def test_embeddingcollection_delegates_identity_not_shadowed():
    # BaseCollection defines these as concrete methods, so __getattr__ never
    # delegates them — the wrapper needs explicit forwarding or it silently
    # reports the no-op default and masks the wrapped backend's identity.
    from mempalace.backends.base import BaseCollection
    from mempalace.backends.embedding_wrapper import EmbeddingCollection

    class _Inner(BaseCollection):
        def __init__(self):
            self._ident = None

        def add(self, **k): ...
        def upsert(self, **k): ...
        def query(self, **k): ...
        def get(self, **k): ...
        def delete(self, **k): ...
        def count(self):
            return 0

        def get_stored_embedder_identity(self):
            return self._ident

        def set_embedder_identity(self, identity):
            self._ident = identity

    inner = _Inner()
    wrapped = EmbeddingCollection(inner)
    wrapped.set_embedder_identity(EmbedderIdentity("minilm", 384))
    assert inner._ident is not None and inner._ident.model_name == "minilm"
    assert wrapped.get_stored_embedder_identity().model_name == "minilm"


# ---------------------------------------------------------------------------
# Enforcement via palace.get_collection (sqlite_exact, no model load)
# ---------------------------------------------------------------------------


@pytest.fixture
def clear_identity_cache():
    from mempalace import palace

    palace._VALIDATED_IDENTITY.clear()
    palace._RECORDED_VERDICT.clear()
    yield
    palace._VALIDATED_IDENTITY.clear()
    palace._RECORDED_VERDICT.clear()


def _seed_sqlite_with_identity(tmp_path, model):
    col = _sqlite_collection(tmp_path)
    col.add(documents=["x"], ids=["a"], metadatas=[{}], embeddings=[[0.1, 0.2, 0.3, 0.4]])
    if model is not None:
        col.set_embedder_identity(EmbedderIdentity(model, 4))
    return col


def test_enforcement_match_does_not_raise(tmp_path, monkeypatch, clear_identity_cache):
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    monkeypatch.setenv("MEMPALACE_BACKEND", "sqlite_exact")
    from mempalace import palace as P

    _seed_sqlite_with_identity(tmp_path, "minilm")
    P._VALIDATED_IDENTITY.clear()
    # Should not raise.
    P.get_collection(str(tmp_path), collection_name="mempalace_drawers", create=False)


def test_enforcement_model_swap_raises(tmp_path, monkeypatch, clear_identity_cache):
    monkeypatch.setenv("MEMPALACE_BACKEND", "sqlite_exact")
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    _seed_sqlite_with_identity(tmp_path, "minilm")
    P._VALIDATED_IDENTITY.clear()
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "embeddinggemma")
    with pytest.raises(EmbedderIdentityMismatchError):
        P.get_collection(str(tmp_path), collection_name="mempalace_drawers", create=False)


def test_enforcement_brand_new_records_current_model(tmp_path, monkeypatch, clear_identity_cache):
    monkeypatch.setenv("MEMPALACE_BACKEND", "sqlite_exact")
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    col = P.get_collection(str(tmp_path), collection_name="mempalace_drawers", create=True)
    got = col.get_stored_embedder_identity()
    assert got is not None and got.model_name == "minilm"


def test_clear_validated_embedder_identity_scoped_to_palace(
    tmp_path, monkeypatch, clear_identity_cache
):
    monkeypatch.setenv("MEMPALACE_BACKEND", "sqlite_exact")
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    keep = (str(tmp_path / "other"), "mempalace_drawers", "minilm")
    drop = (str(tmp_path), "mempalace_drawers", "minilm")
    P._VALIDATED_IDENTITY.add(keep)
    P._VALIDATED_IDENTITY.add(drop)

    P.clear_validated_embedder_identity(str(tmp_path))

    assert keep in P._VALIDATED_IDENTITY
    assert drop not in P._VALIDATED_IDENTITY


def test_enforcement_legacy_with_data_warns(tmp_path, monkeypatch, clear_identity_cache):
    monkeypatch.setenv("MEMPALACE_BACKEND", "sqlite_exact")
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    _seed_sqlite_with_identity(tmp_path, None)  # data, but no recorded identity
    P._VALIDATED_IDENTITY.clear()
    with pytest.warns(EmbedderIdentityUnknownWarning):
        P.get_collection(str(tmp_path), collection_name="mempalace_drawers", create=False)


def test_enforcement_nameless_model_is_a_noop(tmp_path, monkeypatch, clear_identity_cache):
    monkeypatch.setenv("MEMPALACE_BACKEND", "sqlite_exact")
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    _seed_sqlite_with_identity(tmp_path, None)
    P._VALIDATED_IDENTITY.clear()
    # A nameless current embedder cannot enforce — no raise, no warning.
    monkeypatch.setattr("mempalace.embedding.current_model_name", lambda model=None: "")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        P.get_collection(str(tmp_path), collection_name="mempalace_drawers", create=False)


# ---------------------------------------------------------------------------
# set_palace_embedder_identity override path
# ---------------------------------------------------------------------------


def test_set_palace_identity_override_requires_force(tmp_path, monkeypatch, clear_identity_cache):
    monkeypatch.setenv("MEMPALACE_BACKEND", "sqlite_exact")
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    _seed_sqlite_with_identity(tmp_path, "minilm")
    # Recording a different model without force is refused.
    with pytest.raises(EmbedderIdentityMismatchError):
        P.set_palace_embedder_identity(str(tmp_path), model="embeddinggemma", force=False)
    # With force it goes through, recording the name only (no foreign load).
    old, new = P.set_palace_embedder_identity(str(tmp_path), model="embeddinggemma", force=True)
    assert old.model_name == "minilm" and new.model_name == "embeddinggemma"


def test_set_palace_identity_empty_target_raises(tmp_path, monkeypatch):
    # No model given and none configured: recording is a no-op in every backend,
    # so refuse rather than claim a phantom success.
    monkeypatch.setattr("mempalace.config.MempalaceConfig.embedding_model", property(lambda s: ""))
    from mempalace import palace as P

    with pytest.raises(ValueError):
        P.set_palace_embedder_identity(str(tmp_path), model=None)


def test_enforcement_prefers_effective_identity(monkeypatch, clear_identity_cache):
    # A server_embedder collection reports its own effective identity; the
    # configured model must be ignored in favor of it. Here effective and
    # stored disagree, so enforcement raises even though config says "minilm".
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    class _ServerCol:
        def effective_embedder_identity(self):
            return EmbedderIdentity("server-model", 768)

        def get_stored_embedder_identity(self):
            return EmbedderIdentity("other-model", 768)

        def count(self):
            return 5

        def set_embedder_identity(self, identity):
            raise AssertionError("must not record on a mismatch")

    with pytest.raises(EmbedderIdentityMismatchError):
        P._enforce_embedder_identity(_ServerCol(), "/tmp/x", "c", create=False)


@pytest.mark.parametrize("stored_name", ["all-minilm-l6-v2", "none", "minilm"])
def test_server_embedder_stored_names_are_not_normalized(
    monkeypatch, clear_identity_cache, stored_name
):
    """Server-embedder names are arbitrary: an unrecognized stored name is
    compared as is (never read as MiniLM) and never rewritten."""
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    class _ServerCol:
        def effective_embedder_identity(self):
            return EmbedderIdentity("text-embedding-3-small", 0)

        def get_stored_embedder_identity(self):
            return EmbedderIdentity(stored_name, 0)

        def count(self):
            return 5

        def set_embedder_identity(self, identity):
            raise AssertionError("must not rewrite a server-embedder identity")

    with pytest.raises(EmbedderIdentityMismatchError):
        P._enforce_embedder_identity(_ServerCol(), "/tmp/x", "c", create=True)


def test_server_embedder_with_matching_arbitrary_name_passes(monkeypatch, clear_identity_cache):
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    from mempalace import palace as P

    class _ServerCol:
        def effective_embedder_identity(self):
            return EmbedderIdentity("nomic-embed-text", 0)

        def get_stored_embedder_identity(self):
            return EmbedderIdentity("nomic-embed-text", 0)

        def count(self):
            return 5

        def set_embedder_identity(self, identity):
            raise AssertionError("must not rewrite a server-embedder identity")

    P._enforce_embedder_identity(_ServerCol(), "/tmp/x", "c", create=True)


@pytest.mark.parametrize(
    "stored, expected",
    [
        ("minilm", "minilm"),
        ("embeddinggemma", "embeddinggemma"),
        ("openai-compat", "openai-compat"),
        ("embeddinggemma2:google/embeddinggemma-2@abc:768:text:retrieval-v1", None),
        ("all-minilm-l6-v2", "minilm"),
        ("none", "minilm"),
        ("minilm-l6", "minilm"),
        ("embedinggemma2", "minilm"),
        ("gemma", "minilm"),
    ],
)
def test_stored_core_model_names_normalize_to_the_model_that_embedded_them(stored, expected):
    from mempalace.embedding import _normalize_stored_model_name

    assert _normalize_stored_model_name(stored) == (expected or stored)


def test_chroma_corrupt_sidecar_returns_none(tmp_path):
    # A malformed sidecar (non-dict JSON) must not raise — degrade to unknown.
    col = _chroma_collection(tmp_path)
    path = os.path.join(str(tmp_path), "mempalace_embedder.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write('["not", "a", "dict"]')
    assert col.get_stored_embedder_identity() is None
    # And a subsequent set still works (overwrites the junk).
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    assert col.get_stored_embedder_identity().model_name == "minilm"


# ---------------------------------------------------------------------------
# qdrant: identity persisted in the local marker (no live qdrant needed)
# ---------------------------------------------------------------------------


def _qdrant_collection(tmp_path, *, write_marker=True):
    from mempalace.backends.qdrant import QdrantBackend, QdrantCollection, _QdrantConfig

    backend = QdrantBackend()
    config = _QdrantConfig(url="http://localhost:6333", api_key=None, namespace=None)
    ref = PalaceRef(id=str(tmp_path), local_path=str(tmp_path))
    if write_marker:
        backend._write_marker(ref, config)
    # The identity methods read/write the local marker only; the client is
    # never touched, so a placeholder stands in for a live REST connection.
    return QdrantCollection(
        backend=backend,
        client=object(),
        config=config,
        palace=ref,
        collection_name="mempalace_drawers",
        remote_collection="mp_drawers_remote",
    )


def test_qdrant_identity_survives_marker_rewrite(tmp_path):
    from mempalace.backends.qdrant import QdrantBackend, _QdrantConfig

    backend = QdrantBackend()
    config = _QdrantConfig(url="http://localhost:6333", api_key=None, namespace=None)
    ref = PalaceRef(id=str(tmp_path), local_path=str(tmp_path))
    backend._write_marker(ref, config)
    backend._set_embedder_identity(ref, "mempalace_drawers", EmbedderIdentity("minilm", 384))
    backend._write_marker(ref, config)  # rebuild must not wipe embedders
    got = backend._get_embedder_identity(ref, "mempalace_drawers")
    assert got is not None and got.model_name == "minilm" and got.dimension == 384


def test_qdrant_collection_delegates_identity(tmp_path):
    col = _qdrant_collection(tmp_path)
    assert col.get_stored_embedder_identity() is None
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    got = col.get_stored_embedder_identity()
    assert got is not None and got.model_name == "minilm" and got.dimension == 384


def test_qdrant_set_identity_creates_sidecar_when_missing(tmp_path):
    # Brand-new palace whose first write hasn't created the marker yet:
    # recording identity must create it, not silently no-op into permanent
    # "unknown" (the marker-on-write vs record-on-open timing gap).
    col = _qdrant_collection(tmp_path, write_marker=False)
    assert not col._marker_exists()
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    got = col.get_stored_embedder_identity()
    assert got is not None and got.model_name == "minilm"


def _pgvector_collection(tmp_path, *, write_marker=True):
    from mempalace.backends.pgvector import PgVectorBackend, PgVectorCollection, _PgVectorConfig

    backend = PgVectorBackend()
    config = _PgVectorConfig(dsn="postgresql://example", namespace=None)
    ref = PalaceRef(id=str(tmp_path), local_path=str(tmp_path))
    if write_marker:
        backend._write_marker(ref, config)
    return PgVectorCollection(
        backend=backend,
        client=object(),
        config=config,
        palace=ref,
        collection_name="mempalace_drawers",
        table="mp_drawers_t",
    )


def test_pgvector_set_identity_creates_sidecar_when_missing(tmp_path):
    # Same brand-new-palace timing gap as qdrant: recording must create the
    # marker rather than no-op.
    col = _pgvector_collection(tmp_path, write_marker=False)
    assert not col._marker_exists()
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    got = col.get_stored_embedder_identity()
    assert got is not None and got.model_name == "minilm"


def test_qdrant_enforcement_model_swap_raises(tmp_path, monkeypatch, clear_identity_cache):
    # The enforcement check reads the marker (no server) and compares to the
    # configured model — a swap raises just like the local backends.
    from mempalace import palace as P

    col = _qdrant_collection(tmp_path)
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "embeddinggemma")
    with pytest.raises(EmbedderIdentityMismatchError):
        P._enforce_embedder_identity(col, str(tmp_path), "mempalace_drawers", create=False)


# ── the identity sidecar is replaced atomically ───────────────────────────────


def _sidecar_dir_entries(path):
    """The sidecar folder's files less the writers' lock file (kept on purpose, #803): no temp
    file may be left behind."""
    lock = "." + path.name + ".lock"
    return sorted(p.name for p in path.parent.iterdir() if p.name != lock)


def test_sidecar_write_keeps_other_entries_and_owner_only_mode(tmp_path):
    import stat

    from mempalace.backends import _sidecar

    path = tmp_path / "mempalace_embedder.json"
    _sidecar.write_embedder_sidecar(str(path), "mempalace_drawers", EmbedderIdentity("minilm", 384))
    _sidecar.write_embedder_sidecar(str(path), "mempalace_closets", EmbedderIdentity("minilm", 384))
    data = json.loads(path.read_text())
    assert set(data) == {"mempalace_drawers", "mempalace_closets"}
    assert _sidecar_dir_entries(path) == ["mempalace_embedder.json"]
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("failure", ["mid-write", "fsync", "replace"])
def test_a_failed_sidecar_write_leaves_the_previous_sidecar_intact(tmp_path, monkeypatch, failure):
    """A crash or I/O error mid-write must not truncate the sidecar: a
    truncated file reads back as "no identity recorded", which turns a
    recorded palace into a legacy one."""
    from mempalace.backends import _sidecar

    path = tmp_path / "mempalace_embedder.json"
    _sidecar.write_embedder_sidecar(str(path), "mempalace_drawers", EmbedderIdentity("minilm", 384))
    before = path.read_text()

    def boom(*args, **kwargs):
        raise OSError(28, "No space left on device")

    if failure == "mid-write":

        def dump_half(obj, fp, **kwargs):
            fp.write(json.dumps(obj)[:10])
            boom()

        monkeypatch.setattr(_sidecar.json, "dump", dump_half)
    elif failure == "fsync":
        monkeypatch.setattr(_sidecar.os, "fsync", boom)
    else:
        monkeypatch.setattr(_sidecar.os, "replace", boom)

    if failure == "fsync":
        _sidecar.write_embedder_sidecar(
            str(path), "mempalace_drawers", EmbedderIdentity("embeddinggemma", 768)
        )
    else:
        # A failed write is loud, not silent (the palace would go unrecorded).
        from mempalace.backends.base import EmbedderIdentityRecordError

        with pytest.raises(EmbedderIdentityRecordError, match="No space left"):
            _sidecar.write_embedder_sidecar(
                str(path), "mempalace_drawers", EmbedderIdentity("embeddinggemma", 768)
            )
    monkeypatch.undo()
    if failure == "fsync":
        # fsync is best effort (not every filesystem has it); the write lands.
        assert json.loads(path.read_text())["mempalace_drawers"]["model_name"] == "embeddinggemma"
    else:
        assert path.read_text() == before
    assert _sidecar_dir_entries(path) == ["mempalace_embedder.json"]


# ---------------------------------------------------------------------------
# A cached verdict and a palace made again at the same path (Flow 1c0ffeea)
# ---------------------------------------------------------------------------


class _MetadataIdentityCollection:
    """A collection that keeps its identity in its own metadata (no sidecar file, no private hooks)."""

    def __init__(self, stored=None, rows=0, fail_read=False):
        self.stored, self.rows, self.fail_read = stored, rows, fail_read
        self.reads = self.writes = 0

    def effective_embedder_identity(self):
        return None

    def get_stored_embedder_identity(self):
        self.reads += 1
        if self.fail_read:
            raise OSError("metadata unreadable")
        return self.stored

    def set_embedder_identity(self, identity):
        self.writes += 1
        self.stored = identity

    def count(self):
        return self.rows


@pytest.fixture
def minilm(monkeypatch):
    monkeypatch.setattr("mempalace.embedding.current_model_name", lambda model=None: "minilm")


def _enforce(P, coll, tmp_path, name="mempalace_drawers", create=True):
    P._enforce_embedder_identity(coll, str(tmp_path), name, create=create)


def test_a_recreated_store_is_recorded_despite_a_cached_verdict(
    tmp_path, minilm, clear_identity_cache
):
    from mempalace import palace as P

    old = _MetadataIdentityCollection()
    _enforce(P, old, tmp_path)
    assert old.writes == 1 and old.stored.model_name == "minilm"
    fresh = _MetadataIdentityCollection()  # same path, same collection name, nothing recorded
    _enforce(P, fresh, tmp_path)
    assert fresh.writes == 1 and fresh.stored.model_name == "minilm"
    assert fresh.reads == 1  # one metadata read for the open, as an uncached open makes


def test_a_replacement_recording_another_model_is_refused(tmp_path, minilm, clear_identity_cache):
    from mempalace import palace as P

    _enforce(P, _MetadataIdentityCollection(), tmp_path)
    other = _MetadataIdentityCollection(
        stored=EmbedderIdentity(model_name="embeddinggemma", dimension=0)
    )
    with pytest.raises(EmbedderIdentityMismatchError):
        _enforce(P, other, tmp_path)
    assert other.reads == 1 and other.writes == 0


def test_a_server_embedder_replacement_with_another_dimension_is_refused(
    tmp_path, clear_identity_cache
):
    from mempalace import palace as P

    served = EmbedderIdentity(model_name="served-embed", dimension=768)

    class _Served(_MetadataIdentityCollection):
        def effective_embedder_identity(self):
            return served

    first = _Served()
    _enforce(P, first, tmp_path)
    assert first.stored == served
    narrower = _Served(stored=EmbedderIdentity(model_name="served-embed", dimension=384))
    with pytest.raises(DimensionMismatchError):
        _enforce(P, narrower, tmp_path)


def test_each_collection_is_rechecked_on_its_own(tmp_path, minilm, clear_identity_cache):
    from mempalace import palace as P

    for name in ("mempalace_drawers", "mempalace_closets"):
        _enforce(P, _MetadataIdentityCollection(), tmp_path, name)
    drawers, closets = _MetadataIdentityCollection(), _MetadataIdentityCollection()
    _enforce(P, drawers, tmp_path, "mempalace_drawers")
    _enforce(P, closets, tmp_path, "mempalace_closets")
    assert drawers.writes == 1 and closets.writes == 1


def test_an_unchanged_recorded_store_keeps_the_fast_path(tmp_path, minilm, clear_identity_cache):
    from mempalace import palace as P

    coll = _MetadataIdentityCollection()
    _enforce(P, coll, tmp_path)
    coll.rows = 5
    for _ in range(3):
        _enforce(P, coll, tmp_path)
    assert coll.writes == 1
    assert coll.reads == 1 + 3  # one read per cache hit, no row count, no rewrite


def test_a_failed_recheck_keeps_the_verdict(tmp_path, minilm, clear_identity_cache):
    from mempalace import palace as P

    coll = _MetadataIdentityCollection()
    _enforce(P, coll, tmp_path)
    coll.fail_read = True
    _enforce(P, coll, tmp_path)  # no raise, no write: the probe proves nothing
    assert coll.writes == 1
    key = (str(tmp_path), "mempalace_drawers", "minilm")
    assert key in P._VALIDATED_IDENTITY and key in P._RECORDED_VERDICT


def test_a_legacy_unrecorded_collection_warns_once(tmp_path, minilm, clear_identity_cache):
    from mempalace import palace as P

    coll = _MetadataIdentityCollection(rows=3)
    with pytest.warns(EmbedderIdentityUnknownWarning):
        _enforce(P, coll, tmp_path, create=False)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _enforce(P, coll, tmp_path, create=False)
        _enforce(P, coll, tmp_path, create=True)
    assert coll.writes == 0  # never labelled with the current model


def test_a_legacy_verdict_on_a_store_made_again_empty_records_on_write(
    tmp_path, minilm, clear_identity_cache
):
    from mempalace import palace as P

    with pytest.warns(EmbedderIdentityUnknownWarning):
        _enforce(P, _MetadataIdentityCollection(rows=3), tmp_path, create=False)
    fresh = _MetadataIdentityCollection()
    _enforce(P, fresh, tmp_path, create=False)
    assert fresh.writes == 0  # a read open records nothing
    _enforce(P, fresh, tmp_path, create=True)
    assert fresh.writes == 1 and fresh.stored.model_name == "minilm"


def test_a_read_only_open_never_records_identity(
    tmp_path, monkeypatch, minilm, clear_identity_cache
):
    """A backend that accepts a read-only open with create=True still gets no identity write from it."""
    from mempalace import palace as P

    stores = {}

    class _Backend:
        name = "fake"
        capabilities = frozenset()

        def get_collection(self, *, palace, collection_name, create, options=None):
            return stores.setdefault(collection_name, _MetadataIdentityCollection())

    monkeypatch.setattr(P, "get_backend_for_palace", lambda *a, **k: _Backend())
    ro = P.get_collection(
        str(tmp_path), collection_name="mempalace_drawers", create=True, read_only=True
    )
    assert ro.writes == 0
    rw = P.get_collection(str(tmp_path), collection_name="mempalace_drawers", create=True)
    # the read-only open stayed out of the cache, so this write open records the identity
    assert rw.writes == 1 and rw.stored.model_name == "minilm"


@pytest.mark.parametrize("create", [False, True])
def test_a_legacy_verdict_does_not_pass_a_replacement_recording_another_model(
    tmp_path, minilm, clear_identity_cache, create
):
    from mempalace import palace as P

    with pytest.warns(EmbedderIdentityUnknownWarning):
        _enforce(P, _MetadataIdentityCollection(rows=3), tmp_path, create=False)
    other = _MetadataIdentityCollection(
        rows=3, stored=EmbedderIdentity(model_name="embeddinggemma", dimension=0)
    )
    with pytest.raises(EmbedderIdentityMismatchError):
        _enforce(P, other, tmp_path, create=create)
    assert other.reads == 1 and other.writes == 0


@pytest.mark.parametrize("create", [False, True])
def test_a_legacy_server_verdict_does_not_pass_a_replacement_with_another_dimension(
    tmp_path, clear_identity_cache, create
):
    from mempalace import palace as P

    served = EmbedderIdentity(model_name="served-embed", dimension=768)

    class _Served(_MetadataIdentityCollection):
        def effective_embedder_identity(self):
            return served

    with pytest.warns(EmbedderIdentityUnknownWarning):
        _enforce(P, _Served(rows=3), tmp_path, create=False)
    narrower = _Served(rows=3, stored=EmbedderIdentity(model_name="served-embed", dimension=384))
    with pytest.raises(DimensionMismatchError):
        _enforce(P, narrower, tmp_path, create=create)
    assert narrower.reads == 1 and narrower.writes == 0


# ---------------------------------------------------------------------------
# postgres (#468): identity in the palace sidecar, as pgvector/chroma keep it.
# No live postgres: the identity methods never open a connection.
# ---------------------------------------------------------------------------


def _postgres_collection(palace_dir, collection_name="mempalace_drawers", table_name=None):
    from mempalace.backends.postgres import PostgresCollection

    ref = PalaceRef(id=str(palace_dir), local_path=str(palace_dir))
    return PostgresCollection(
        "postgresql://example",
        table_name=table_name or collection_name,
        palace=ref,
        collection_name=collection_name,
    )


def test_postgres_collection_records_and_reads_identity(tmp_path):
    col = _postgres_collection(tmp_path)
    assert col.get_stored_embedder_identity() is None
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    got = col.get_stored_embedder_identity()
    assert got is not None and got.model_name == "minilm" and got.dimension == 384
    assert col._conn is None  # the database was never touched


def test_postgres_identity_is_keyed_by_collection_name_not_table(tmp_path):
    from mempalace.backends._sidecar import EMBEDDER_SIDECAR_FILENAME

    drawers = _postgres_collection(tmp_path, "mempalace_drawers", table_name="custom_table")
    drawers.set_embedder_identity(EmbedderIdentity("minilm", 384))
    closets = _postgres_collection(tmp_path, "mempalace_closets")
    assert closets.get_stored_embedder_identity() is None
    with open(tmp_path / EMBEDDER_SIDECAR_FILENAME, encoding="utf-8") as f:
        assert set(json.load(f)) == {"mempalace_drawers"}


def test_postgres_set_identity_creates_a_missing_palace_dir(tmp_path):
    col = _postgres_collection(tmp_path / "brand-new")
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    assert col.get_stored_embedder_identity().model_name == "minilm"


def test_postgres_collection_without_a_palace_stays_unknown():
    from mempalace.backends.postgres import PostgresCollection

    col = PostgresCollection("postgresql://example")
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))  # no palace dir: a no-op
    assert col.get_stored_embedder_identity() is None


def test_postgres_backend_hands_the_palace_to_its_collections(tmp_path, monkeypatch):
    from mempalace.backends.postgres import PostgresBackend, PostgresCollection

    monkeypatch.setattr(PostgresCollection, "_open", lambda self, create=False: None)
    backend = PostgresBackend(dsn="postgresql://example")
    ref = PalaceRef(id=str(tmp_path), local_path=str(tmp_path))
    col = backend.get_collection(palace=ref, collection_name="mempalace_drawers")
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    again = PostgresBackend(dsn="postgresql://example").get_collection(
        palace=ref, collection_name="mempalace_drawers"
    )
    assert again.get_stored_embedder_identity().model_name == "minilm"


def test_postgres_enforcement_refuses_another_model(tmp_path, monkeypatch, clear_identity_cache):
    from mempalace import palace as P

    col = _postgres_collection(tmp_path)
    col.set_embedder_identity(EmbedderIdentity("minilm", 384))
    monkeypatch.setattr(col, "count", lambda *a, **k: 5, raising=False)
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "embeddinggemma")
    with pytest.raises(EmbedderIdentityMismatchError):
        P._enforce_embedder_identity(col, str(tmp_path), "mempalace_drawers", create=True)


def test_postgres_enforcement_records_an_empty_collection_on_first_write(
    tmp_path, monkeypatch, clear_identity_cache
):
    from mempalace import palace as P

    col = _postgres_collection(tmp_path)
    monkeypatch.setattr(col, "count", lambda *a, **k: 0, raising=False)
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    P._enforce_embedder_identity(col, str(tmp_path), "mempalace_drawers", create=True)
    got = col.get_stored_embedder_identity()
    assert got is not None and got.model_name == "minilm"


def test_postgres_enforcement_on_a_populated_unrecorded_palace_warns_and_writes_nothing(
    tmp_path, monkeypatch, clear_identity_cache
):
    """The live palace today: populated, nothing recorded. A write open warns; no sidecar appears."""
    from mempalace import palace as P
    from mempalace.backends._sidecar import EMBEDDER_SIDECAR_FILENAME
    from mempalace.backends.base import EmbedderIdentityUnknownWarning

    col = _postgres_collection(tmp_path)
    monkeypatch.setattr(col, "count", lambda *a, **k: 2_400_000, raising=False)
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    with pytest.warns(EmbedderIdentityUnknownWarning):
        P._enforce_embedder_identity(col, str(tmp_path), "mempalace_drawers", create=True)
    assert col.get_stored_embedder_identity() is None
    assert not (tmp_path / EMBEDDER_SIDECAR_FILENAME).exists()


def test_status_reports_the_recorded_identity(tmp_path):
    from mempalace import mcp_server

    assert mcp_server._recorded_embedder_identity(str(tmp_path), "mempalace_drawers") == {
        "state": "unknown"
    }
    _postgres_collection(tmp_path).set_embedder_identity(EmbedderIdentity("minilm", 384))
    assert mcp_server._recorded_embedder_identity(str(tmp_path), "mempalace_drawers") == {
        "state": "recorded",
        "model_name": "minilm",
        "dimension": 384,
    }
    assert mcp_server._recorded_embedder_identity(None, "mempalace_drawers") == {"state": "unknown"}


def test_daemon_status_prints_the_embedder_line(monkeypatch, capsys):
    from mempalace import cli

    monkeypatch.setattr(cli, "_daemon_url", lambda: "http://stand-in:8085")
    recorded = {"state": "recorded", "model_name": "minilm", "dimension": 384}
    cli._print_daemon_status({"total_drawers": 3, "wings": {}, "embedder_identity": recorded})
    assert "embedder: minilm (dim 384)" in capsys.readouterr().out
    cli._print_daemon_status(
        {"total_drawers": 3, "wings": {}, "embedder_identity": {"state": "unknown"}}
    )
    assert "embedder: not recorded" in capsys.readouterr().out
    cli._print_daemon_status({"total_drawers": 3, "wings": {}})  # an older daemon: no line
    assert "embedder:" not in capsys.readouterr().out


def test_postgres_backend_does_not_alias_two_collections_on_one_table(tmp_path, monkeypatch):
    """Two logical collections of one palace sharing a table_name override keep their own
    identity entries: the backend's collection cache is keyed by collection name too (#803 r1)."""
    from mempalace.backends.postgres import PostgresBackend, PostgresCollection

    monkeypatch.setattr(PostgresCollection, "_open", lambda self, create=False: None)
    backend = PostgresBackend(dsn="postgresql://example")
    ref = PalaceRef(id=str(tmp_path), local_path=str(tmp_path))
    shared = {"table_name": "shared_table"}
    drawers = backend.get_collection(
        palace=ref, collection_name="mempalace_drawers", options=shared
    )
    closets = backend.get_collection(
        palace=ref, collection_name="mempalace_closets", options=shared
    )
    assert drawers is not closets
    drawers.set_embedder_identity(EmbedderIdentity("minilm", 384))
    assert closets.get_stored_embedder_identity() is None
    assert drawers.get_stored_embedder_identity().model_name == "minilm"


# ---------------------------------------------------------------------------
# #803 CodeRabbit round on c2039405 (5047946250, 5047946274, 5047946262).
# ---------------------------------------------------------------------------


def test_a_second_sidecar_writer_mid_write_keeps_its_entry(tmp_path, monkeypatch):
    """A writer that runs while another sits between its read and its replace must not lose
    its entry: read, merge and replace are one locked step (5047946250)."""
    import threading

    from mempalace.backends import _sidecar as S

    path = str(tmp_path / S.EMBEDDER_SIDECAR_FILENAME)
    real = S._write_atomically
    other = {}

    def write_closets():
        S.write_embedder_sidecar(path, "mempalace_closets", EmbedderIdentity("minilm", 384))

    def replace_after_a_rival(p, data):
        if not other:
            other["t"] = threading.Thread(target=write_closets)
            other["t"].start()
            other["t"].join(0.5)  # unlocked, the rival finishes here and this replace drops it
        real(p, data)

    monkeypatch.setattr(S, "_write_atomically", replace_after_a_rival)
    S.write_embedder_sidecar(path, "mempalace_drawers", EmbedderIdentity("minilm", 384))
    other["t"].join(5)
    assert not other["t"].is_alive()
    with open(path, encoding="utf-8") as f:
        assert set(json.load(f)) == {"mempalace_drawers", "mempalace_closets"}
    lock = tmp_path / ("." + S.EMBEDDER_SIDECAR_FILENAME + ".lock")
    assert lock.is_file()
    if os.name == "posix":  # Windows derives st_mode from file attributes
        assert (lock.stat().st_mode & 0o077) == 0  # owner-only, like the sidecar


@pytest.mark.parametrize(
    "raw",
    [
        b'{"mempalace_drawers": {"model_name": "minilm", "dimension": "invalid"}}',
        b'{"mempalace_drawers": {"model_name": "minilm", "dimension": [384]}}',
        b'{"mempalace_drawers": {"model_name": "minilm", "dimension": 1e999}}',
        b'\xff\xfe{"mempalace_drawers": {}}',
    ],
    ids=["text-dimension", "list-dimension", "infinite-dimension", "not-utf8"],
)
def test_a_malformed_sidecar_reads_as_unknown_and_status_still_answers(tmp_path, raw):
    """Bad field values or bytes in the sidecar are the unknown state, never an exception
    that takes the status payload down with it (5047946274)."""
    from mempalace import mcp_server
    from mempalace.backends._sidecar import EMBEDDER_SIDECAR_FILENAME, read_embedder_sidecar

    path = tmp_path / EMBEDDER_SIDECAR_FILENAME
    path.write_bytes(raw)
    assert read_embedder_sidecar(str(path), "mempalace_drawers") is None
    assert mcp_server._recorded_embedder_identity(str(tmp_path), "mempalace_drawers") == {
        "state": "unknown"
    }


def test_a_malformed_entry_leaves_a_valid_one_readable(tmp_path):
    from mempalace.backends._sidecar import EMBEDDER_SIDECAR_FILENAME, read_embedder_sidecar

    path = tmp_path / EMBEDDER_SIDECAR_FILENAME
    path.write_text(
        json.dumps(
            {
                "mempalace_drawers": {"model_name": "minilm", "dimension": 384},
                "mempalace_closets": {"model_name": "minilm", "dimension": "invalid"},
            }
        ),
        encoding="utf-8",
    )
    got = read_embedder_sidecar(str(path), "mempalace_drawers")
    assert got is not None and got.model_name == "minilm" and got.dimension == 384
    assert read_embedder_sidecar(str(path), "mempalace_closets") is None


def _mcp_on_postgres(monkeypatch, palace_dir):
    from types import SimpleNamespace

    from mempalace import mcp_server
    from mempalace.backends.postgres import PostgresCollection

    monkeypatch.setattr(PostgresCollection, "_open", lambda self, create=False: None)
    monkeypatch.setattr(PostgresCollection, "_ensure_setup", lambda self, create=False: None)
    monkeypatch.setattr(PostgresCollection, "count", lambda self, *a, **k: 5)
    monkeypatch.setattr("mempalace.palace._maybe_attach_writethrough", lambda *a, **k: None)
    monkeypatch.setattr(
        mcp_server,
        "_config",
        SimpleNamespace(
            backend="postgres",
            postgres_dsn="postgresql://example",
            palace_path=str(palace_dir),
            collection_name="mempalace_drawers",
        ),
    )
    monkeypatch.setattr(mcp_server, "_postgres_backend_cache", None)
    monkeypatch.setattr(mcp_server, "_collection_cache", None)
    monkeypatch.setattr(mcp_server, "_collection_open_error", None)
    monkeypatch.setattr(mcp_server, "_last_backend_error", None)
    return mcp_server


def test_the_mcp_postgres_write_open_refuses_another_model_on_every_open(
    tmp_path, monkeypatch, clear_identity_cache
):
    """The MCP postgres open runs the RFC 001 check, as the chroma open does through
    _checked_chroma_collection; the second open, a backend cache hit, is refused too (5047946262)."""
    mcp_server = _mcp_on_postgres(monkeypatch, tmp_path)
    _postgres_collection(tmp_path).set_embedder_identity(EmbedderIdentity("minilm", 384))
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "embeddinggemma")
    for _ in range(2):
        assert mcp_server._get_collection_postgres(create=True) is None
        assert mcp_server._collection_open_error is not None
        assert mcp_server._last_backend_error is None  # a model refusal, not an outage
    assert mcp_server._postgres_backend_cache is not None


def test_the_mcp_postgres_open_with_the_recorded_model_returns_the_collection(
    tmp_path, monkeypatch, clear_identity_cache
):
    mcp_server = _mcp_on_postgres(monkeypatch, tmp_path)
    _postgres_collection(tmp_path).set_embedder_identity(EmbedderIdentity("minilm", 384))
    monkeypatch.setenv("MEMPALACE_EMBEDDING_MODEL", "minilm")
    for create in (True, True, False):
        col = mcp_server._get_collection_postgres(create=create)
        assert col is not None
        assert mcp_server._collection_open_error is None


def test_a_sidecar_that_is_not_utf8_is_kept_and_the_record_refused(tmp_path):
    """Bytes that do not decode are not "no entries": replacing the file would drop the identities
    it holds (CodeRabbit 5093663876). Bad JSON still starts over, as before this PR."""
    from mempalace.backends import _sidecar as S
    from mempalace.backends.base import EmbedderIdentityRecordError

    path = tmp_path / S.EMBEDDER_SIDECAR_FILENAME
    raw = json.dumps({"mempalace_drawers": {"model_name": "minilm", "dimension": 384}}).encode("utf-16")
    path.write_bytes(raw)
    with pytest.raises(EmbedderIdentityRecordError):
        S.write_embedder_sidecar(str(path), "mempalace_closets", EmbedderIdentity("minilm", 384))
    assert path.read_bytes() == raw


@pytest.mark.parametrize(
    "call",
    [
        lambda m: m.tool_rate_memory("drawer_x", True),
        lambda m: m.tool_rename_wing("wing_a", "wing_b"),
        lambda m: m.tool_list_tags(),
    ],
    ids=["rate_memory", "rename_wing", "list_tags"],
)
def test_these_tools_report_the_model_refusal_not_no_palace(monkeypatch, call):
    """A refused open is reported as the refusal by every tool, not as "No palace found" or an
    earlier outage (CodeRabbit 5093663889)."""
    from mempalace import mcp_server

    refusal = {"error": "embedder_identity_mismatch", "message": "recorded minilm, configured gemma"}
    monkeypatch.setattr(mcp_server, "_get_collection", lambda *a, **k: None)
    monkeypatch.setattr(mcp_server, "_collection_open_error", refusal)
    monkeypatch.setattr(mcp_server, "_last_backend_error", {"type": "OperationalError", "message": "old outage"})
    out = call(mcp_server)
    assert out["error"] == "embedder_identity_mismatch"
