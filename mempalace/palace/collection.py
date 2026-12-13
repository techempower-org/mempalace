# Loaded into mempalace.palace via exec (see __init__.py). Not a standalone module.
if __name__ != "mempalace.palace":
    raise ImportError(f"{__name__} is an implementation fragment; import mempalace.palace")


def clear_validated_embedder_identity(palace_path: Optional[str] = None) -> None:
    """Drop cached embedder-identity verdicts so the next open re-checks.

    Read-only opens of an empty collection can mark a key as validated without
    recording identity on disk (``create=False``). When MCP later promotes that
    reader to a writable owner, the writable open must re-run enforcement so
    the first drawers still get labelled with the active model.
    """
    if palace_path is None:
        _VALIDATED_IDENTITY.clear()
        _RECORDED_VERDICT.clear()
        return
    palace_key = str(palace_path)
    stale = [key for key in _VALIDATED_IDENTITY if key and key[0] == palace_key]
    for key in stale:
        _VALIDATED_IDENTITY.discard(key)
        _RECORDED_VERDICT.discard(key)


def _collection_has_rows(collection, palace_path, collection_name) -> Optional[bool]:
    """Whether ``collection`` holds any drawer; ``None`` when that is unknown.

    For Chroma this reads one row from chroma.sqlite3 instead of calling
    ``count()``: on a freshly built client ``count()`` loads the whole HNSW
    segment while holding the GIL, so on a large palace this bookkeeping check
    stalled every thread in the process, and loaded the full index for a
    wake-up that reads ten drawers. Other backends, and a Chroma database the
    read cannot reach, fall back to ``count()``.
    """
    from ..backends.chroma import ChromaCollection, _sqlite_collection_has_rows

    inner = collection._inner if isinstance(collection, EmbeddingCollection) else collection
    if isinstance(inner, ChromaCollection):
        has_rows = _sqlite_collection_has_rows(str(palace_path), str(collection_name))
        if has_rows is not None:
            return has_rows
    # Preflight HNSW divergence before touching count(): count() on a diverged
    # segment can raise chromadb's rust-level PanicException or hard-segfault
    # (#1222), which no try/except can catch. This bookkeeping-only check
    # skips itself on a diverged palace instead.
    try:
        from ..backends.chroma import hnsw_capacity_status

        if hnsw_capacity_status(str(palace_path), str(collection_name)).get("diverged"):
            return None
    except Exception:
        pass
    try:
        return collection.count() > 0
    except Exception:
        return None


def _server_embedder_identity(collection):
    """The identity a ``server_embedder`` collection reports, or ``None``.

    A server_embedder backend embeds with its own model and ignores the core
    embedder; ``effective_embedder_identity()`` returning a named identity is
    how it says so. ``None`` means the core (configured) embedder does the
    embedding.
    """
    try:
        effective = collection.effective_embedder_identity()
    except Exception:
        return None
    if effective is not None and getattr(effective, "model_name", ""):
        return effective
    return None


def _normalize_legacy_identity(collection, stored, *, create):
    """Read a core embedder's legacy recorded name as the model behind it.

    Older builds recorded the raw configured name while embedding anything
    unrecognized with MiniLM, so a recorded ``"all-minilm-l6-v2"`` or
    ``"none"`` is a MiniLM palace (see ``_normalize_stored_model_name``). A
    write open (``create``) records the normalized name; a read open only
    compares with it.
    """
    from ..backends.base import EmbedderIdentity
    from ..embedding import _normalize_stored_model_name

    normalized = _normalize_stored_model_name(stored.model_name)
    if normalized == stored.model_name:
        return stored
    stored = EmbedderIdentity(model_name=normalized, dimension=stored.dimension)
    if create:
        try:
            collection.set_embedder_identity(stored)
        except Exception as exc:
            # Not fatal: the palace stays protected, the legacy name keeps
            # reading as the normalized one. Say so rather than hide it.
            logger.warning("could not rewrite the legacy embedder identity: %s", exc)
    return stored


_UNREAD = object()  # the identity was not read yet this open


def _enforce_embedder_identity(
    collection,
    palace_path,
    collection_name,
    *,
    create,
    repeat_unknown_warning=False,
) -> None:
    """Check (and, for a brand-new collection, record) embedder identity (RFC 001).

    Check at open so a model swap fails fast — before any query silently
    returns degraded results. Record only when the collection is brand-new and
    empty: recording the *current* model on a legacy palace that already holds
    vectors from an unknown model would mislabel it, so populated-but-unrecorded
    collections warn instead and are resolved with
    ``mempalace palace set-embedder``.

    ``repeat_unknown_warning`` bypasses the process cache so a long-lived Hub
    can reproduce the warning a standalone CLI process emits on every search.

    Bookkeeping must never break memory operations: only the deliberate
    identity/dimension mismatch propagates, plus
    :class:`~mempalace.backends.base.EmbedderIdentityRecordError` when a write
    open cannot record a brand-new collection's identity (writing on would
    leave it unprotected against a later model swap); every other error is
    swallowed.
    """
    import warnings

    from ..backends.base import (
        DimensionMismatchError,
        EmbedderIdentity,
        EmbedderIdentityMismatchError,
        EmbedderIdentityRecordError,
        EmbedderIdentityUnknownWarning,
        check_embedder_identity,
    )
    from ..embedding import current_model_name

    # A server_embedder backend embeds with its own model and ignores the
    # injected/core embedder, so its effective identity — not the configured
    # model — is what must be checked and recorded. Fall back to the configured
    # model name for the normal (core-embedder) case.
    current: Optional[EmbedderIdentity] = None
    effective = _server_embedder_identity(collection)
    core_embedder = effective is None
    if not core_embedder:
        current = effective
    else:
        try:
            model_name = current_model_name()
        except Exception:
            return
        if not model_name:
            return  # nameless embedder — cannot enforce identity
        current = EmbedderIdentity(model_name=model_name, dimension=0)

    model_name = current.model_name
    key = (str(palace_path), str(collection_name), model_name)
    # A verdict holds for the store it was made on. A palace deleted and made again (or restored) at the same
    # path in one process (a long-lived daemon; pytest reusing a passed test's tmp dir) reaches the same key
    # (Flow 1c0ffeea). So a cache hit still reads this collection's identity, once (the read an uncached open
    # makes), and runs the whole check on that read: a store that now records another model or dimension is
    # refused, one that records none is recorded when empty. What the cache still saves is the row check and
    # the warning for a populated legacy collection that recorded nothing then and records nothing now. A
    # failed read proves nothing: the verdict stands.
    prefetched: object = _UNREAD
    if key in _VALIDATED_IDENTITY and not repeat_unknown_warning:
        try:
            prefetched = collection.get_stored_embedder_identity()
        except Exception:
            logger.debug("embedder-identity recheck failed for %s", collection_name, exc_info=True)
            return
        if (
            prefetched is None
            and key not in _RECORDED_VERDICT
            and not (
                create and _collection_has_rows(collection, palace_path, collection_name) is False
            )
        ):
            return  # the same unrecorded legacy collection: already warned this process
        _VALIDATED_IDENTITY.discard(key)
        _RECORDED_VERDICT.discard(key)

    if prefetched is not _UNREAD:
        stored = prefetched
    else:
        try:
            stored = collection.get_stored_embedder_identity()
        except Exception:
            logger.debug("embedder-identity read failed for %s", collection_name, exc_info=True)
            return
    unrecorded = False
    recorded = stored is not None
    if core_embedder and stored is not None and getattr(stored, "model_name", ""):
        normalized = _normalize_legacy_identity(collection, stored, create=create)
        # A read open compares with the normalized name but does not write it;
        # stay out of the cache so the next write open records it.
        unrecorded = normalized is not stored and not create
        stored = normalized
    try:
        state = check_embedder_identity(stored, current)
    except (EmbedderIdentityMismatchError, DimensionMismatchError):
        raise  # deliberate, user-facing — the whole point of the contract
    except Exception:
        return

    if state == "unknown" and stored is None:
        has_rows = _collection_has_rows(collection, palace_path, collection_name)
        if has_rows is False:
            # A read open of an empty, unrecorded collection records nothing;
            # stay out of the cache so the next write open in this process
            # still records it.
            unrecorded = not create
            if create:
                try:
                    collection.set_embedder_identity(current)
                    recorded = True
                except EmbedderIdentityRecordError:
                    raise
                except Exception:
                    logger.debug("embedder-identity record failed", exc_info=True)
        elif has_rows:
            if model_name.startswith("embeddinggemma2:"):
                raise EmbedderIdentityMismatchError(
                    f"collection {collection_name!r} has vectors but no recorded embedding identity; "
                    "the vectors may come from a different model or modality configuration. "
                    "Rebuild the index before using it with EmbeddingGemma 2."
                )
            warnings.warn(
                f"palace collection {collection_name!r} has no recorded embedder "
                f"identity; assuming the current model {model_name!r}. Run "
                "`mempalace palace set-embedder --model <name>` to record it.",
                EmbedderIdentityUnknownWarning,
                stacklevel=2,
            )

    if not unrecorded:
        _VALIDATED_IDENTITY.add(key)
        if recorded:
            _RECORDED_VERDICT.add(key)
        else:
            _RECORDED_VERDICT.discard(key)


# The closets collection name is fixed (not user-configurable) — it is the
# searchable index layer and MemPalace never opens a differently-named closets
# store. Mirrored independently in repair.py as ``CLOSETS_COLLECTION_NAME``.
CLOSETS_COLLECTION_NAME = "mempalace_closets"
ASSETS_COLLECTION_NAME = "mempalace_assets"
# Drawers from a source adapter whose privacy class is ``sensitive`` (RFC 002
# privacy classes: known PII, health or financial content, such as phone calls with outside
# parties). Search, status, wake-up and the daemon's fast paths open only the
# configured drawers collection, so nothing reads this one unless it is named.
PRIVATE_COLLECTION_NAME = "mempalace_private_drawers"


def _allowed_wrapper_collection_names() -> List[str]:
    """The collection names the ``get_collection`` wrapper routes through.

    The configured drawers collection, closets collection, fixed media
    assets collection and the private drawers collection are first-class to MemPalace. Every other name points at a store the search/CLI/MCP
    layer never reads — the exact silent-miss failure of issue ``#2347``.
    """
    from ..config import get_configured_collection_name

    allowed = [
        get_configured_collection_name(),
        CLOSETS_COLLECTION_NAME,
        ASSETS_COLLECTION_NAME,
        PRIVATE_COLLECTION_NAME,
    ]
    seen: set[str] = set()
    out: list[str] = []
    for name in allowed:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


class CollectionNameMismatchError(ValueError):
    """Raised when ``get_collection(collection_name=...)`` names a collection the
    palace wrapper does not own.

    The wrapper (``mempalace.palace.get_collection``) front-loads exactly two
    collections: the configured drawers collection (default
    ``mempalace_drawers``, overridable in config) and ``mempalace_closets`` (the
    searchable index layer). Opening any other name would create or touch a
    store the rest of MemPalace never reads — so data upserted through it would
    be invisible to search, MCP, and repair — instead of the caller discovering
    the miss once their reads come back empty.

    Subclass of :class:`ValueError` so callers that already catch the generic
    type for a bad string keep working, while ``except
    CollectionNameMismatchError`` gives the specific signal. This is a distinct
    failure from :class:`mempalace.backends.CollectionNotInitializedError`
    (palace + DB present, collection simply not bootstrapped yet): this one means
    the *name* is not one MemPalace routes reads/writes through.
    """

    def __init__(self, requested: str, allowed: List[str], palace_path: Optional[str] = None):
        self.requested = requested
        self.allowed = list(allowed)
        self.palace_path = palace_path
        where = f" in {palace_path}" if palace_path else ""
        allowed_str = ", ".join(repr(n) for n in allowed)
        super().__init__(
            f"collection {requested!r} is not a MemPalace collection{where}: "
            f"get_collection routes reads and writes through {allowed_str} only. "
            f"Opening {requested!r} would create or touch a store the rest of "
            f"MemPalace never reads, so data upserted through it would be "
            f"invisible to search, MCP, and repair. Use one of the configured "
            f"names — the drawers collection name (default "
            f"'mempalace_drawers', overridable in config; expose it with "
            f"``get_configured_collection_name()``), the closets collection "
            f"``get_closets_collection()``, or the fixed ``mempalace_assets`` "
            f"collection — not an ad-hoc string."
        )


def get_collection(
    palace_path: str,
    collection_name: Optional[str] = None,
    create: bool = True,
    backend: Optional[str] = None,
    read_only: bool = False,
    _skip_identity_check: bool = False,
    _skip_name_check: bool = False,
):
    """Get a first-class MemPalace collection (drawers, closets, or media assets).

    The wrapper front-loads the drawers, closets, and fixed media asset collections and is the public surface
    MCP, miners, the search layer, and the CLI use to open a palace:

    * the **drawers** collection — the verbatim document store. Its name is
      configurable (default ``mempalace_drawers``); read it via
      :func:`mempalace.config.get_configured_collection_name` rather than
      hard-coding the string.
    * the **closets** collection — the searchable index layer. Always named
      :data:`mempalace.palace.CLOSETS_COLLECTION_NAME`` ("mempalace_closets");
      open it through :func:`mempalace.palace.get_closets_collection`.
    * the **media assets** collection — local image, audio, and video references
      stored separately from drawer documents. Always named
      :data:`mempalace.palace.ASSETS_COLLECTION_NAME`.

    Any other name points to a store the rest of MemPalace never reads, so data
    upserted through it stays invisible to search/CLI/MCP. ``get_collection``
    therefore raises :class:`CollectionNameMismatchError` (a ``ValueError``)
    naming both the offending and allowed strings, instead of silently creating
    that orphan collection (issue ``#2347``). Passing ``collection_name=None``
    resolves to the configured drawers name and always succeeds.

    ``read_only=True`` asks local backends to open storage without schema
    initialization, migrations, or metadata writes. Backends that support a
    genuine read-only mode receive it through the backend ``options`` mapping.

    `collection_name=None` means "the configured drawers collection" and resolves through
    `mempalace.config.get_configured_collection_name()` (env `MEMPALACE_COLLECTION_NAME` overrides the config file).
    An explicit name must be one the wrapper owns (upstream #2347): the configured drawers name or the closets
    collection. An explicit "mempalace_drawers" is therefore rejected when a custom name is configured (the
    silent-miss case #2347 exists for). Callers that mean the drawers collection pass None. (The fork used to
    map an explicit default name onto the configured one, the #665 shim; nothing relies on it after the 2026-10
    upstream sync.)

    ``backend`` explicitly selects a backend (CLI ``--backend`` / RFC 001);
    when omitted, resolution follows ``resolve_backend_name`` (config, env,
    detected artifacts, chroma default) with mismatch protection.

    ``_skip_identity_check`` bypasses the embedder-identity enforcement so the
    ``set-embedder`` override path can open a palace whose recorded model
    differs from the current one (the very state it exists to repair).

    ``_skip_name_check`` is the maintenance escape hatch for tools like
    ``mempalace_repair_encoding --collection NAME`` that must be able to open a
    legacy ad-hoc collection name deliberately created before this check
    existed. Callers on this path take the risk of a mismatched-name orphan;
    they are explicit and self-aware. The common programmatic-API misuse this
    check exists to prevent never uses this flag and still fails loudly.
    """
    config = MempalaceConfig()
    from ..config import get_configured_collection_name

    if get_configured_collection_name() == PRIVATE_COLLECTION_NAME:
        # Every search, status and wake-up path opens the configured name, explicitly or by
        # default, so this configuration would serve the private drawers to all of them.
        raise ValueError(
            f"the drawers collection may not be configured as {PRIVATE_COLLECTION_NAME!r}; "
            "that name is reserved for sensitive sources"
        )
    if collection_name is None:
        collection_name = get_configured_collection_name()
    # Upstream #2347: fail loudly on a name the wrapper does not own. An explicit default name is rejected when a custom
    # name is configured (the silent-miss case); callers that mean "the drawers collection" pass None.
    if not _skip_name_check:
        allowed = _allowed_wrapper_collection_names()
        if collection_name not in allowed:
            raise CollectionNameMismatchError(collection_name, allowed, palace_path)
    # Read (and so validate) the configured model before the backend can
    # create a palace folder, collection or identity sidecar: a misspelled
    # model name (UnknownEmbeddingModelError) must leave nothing behind.
    configured_model = config.embedding_model
    if collection_name == ASSETS_COLLECTION_NAME:
        # Validate provider configuration before opening storage. The identity
        # checker intentionally degrades gracefully for legacy collections,
        # but invalid EmbeddingGemma 2 settings must not be hidden by it.
        if configured_model == "embeddinggemma2":
            from ..embedding import get_embedding_function

            get_embedding_function(model="embeddinggemma2")
    backend_obj = get_backend_for_palace(palace_path, explicit=backend)
    # The fork needs the name only to thread the postgres DSN (#665); take it from the backend actually returned.
    backend_name = getattr(backend_obj, "name", None) or resolve_backend_name(
        palace_path, explicit=backend
    )
    palace_ref = PalaceRef(id=palace_path, local_path=palace_path)
    backend_options = {}
    if read_only:
        backend_options["read_only"] = True
    if backend_name == "postgres" and config.postgres_dsn:
        # Fork-side postgres backend needs its DSN threaded through (#665).
        backend_options["dsn"] = config.postgres_dsn
    preferred_kwargs = {
        "palace": palace_ref,
        "collection_name": collection_name,
        "create": create,
    }
    if backend_options:
        preferred_kwargs["options"] = backend_options
    try:
        collection = backend_obj.get_collection(**preferred_kwargs)
    except TypeError as exc:
        msg = str(exc)
        # Plugin backends may still use the pre-options signature. Drop
        # ``options`` first so read_only degrades gracefully instead of
        # hard-failing TypeError on third-party entry points.
        if backend_options is not None and "options" in msg:
            preferred_kwargs.pop("options", None)
            try:
                collection = backend_obj.get_collection(**preferred_kwargs)
            except TypeError as nested:
                if "unexpected keyword argument 'palace'" not in str(nested):
                    raise
                collection = backend_obj.get_collection(
                    palace_path,
                    collection_name=collection_name,
                    create=create,
                )
        elif "unexpected keyword argument 'palace'" not in msg:
            raise
        else:
            legacy_kwargs = {
                "collection_name": collection_name,
                "create": create,
            }
            if backend_options is not None:
                legacy_kwargs["options"] = backend_options
            try:
                collection = backend_obj.get_collection(palace_path, **legacy_kwargs)
            except TypeError as nested:
                if backend_options is None or "options" not in str(nested):
                    raise
                collection = backend_obj.get_collection(
                    palace_path,
                    collection_name=collection_name,
                    create=create,
                )
    if "requires_explicit_embeddings" in getattr(backend_obj, "capabilities", frozenset()):
        collection = EmbeddingCollection(collection)
    if backend_name == "postgres" and hasattr(collection, "set_kg_writethrough"):
        # KG write-through rides along on the fork's postgres collections
        # (drawers and closets alike) — see _maybe_attach_writethrough.
        _maybe_attach_writethrough(collection, config.postgres_dsn)
    if not _skip_identity_check:
        # A read-only open never writes, identity included: it stays out of the cache like any read open
        # of an unrecorded collection, so the next write open records it.
        _enforce_embedder_identity(
            collection, palace_path, collection_name, create=create and not read_only
        )
    return collection


def _backend_has_server_embedder(palace_path, backend) -> bool:
    """Whether the palace's backend advertises ``server_embedder``."""
    try:
        capabilities = get_backend_for_palace(palace_path, explicit=backend).capabilities
    except Exception:
        return False
    return "server_embedder" in capabilities


def set_palace_embedder_identity(
    palace_path: str,
    model: Optional[str] = None,
    *,
    force: bool = False,
    backend: Optional[str] = None,
    collection_name: Optional[str] = None,
):
    """Record (or force-override) a palace collection's embedder identity (RFC 001).

    Backs ``mempalace palace set-embedder``. Returns ``(old, new)`` identities.
    Without ``force``, refuses to overwrite an existing identity that names a
    different model (the user must confirm they know the vectors are
    compatible). Opens with the identity check skipped so a mismatched palace —
    the exact state being repaired — can be opened at all.
    """
    from ..backends.base import EmbedderIdentity, EmbedderIdentityMismatchError
    from ..config import MempalaceConfig
    from ..embedding import (
        _normalize_stored_model_name,
        _resolve_embedding_model,
        current_model_name,
        get_embedder_identity,
        get_embedding_function,
    )

    configured = MempalaceConfig().embedding_model
    requested = (model or "").strip().lower()
    target = requested or (configured or "").strip().lower()
    if not target:
        # No model given and none configured — there is nothing to record, and
        # recording a nameless identity is a silent no-op in every backend.
        raise ValueError(
            "no embedder model to record: pass --model NAME or configure MEMPALACE_EMBEDDING_MODEL"
        )
    if requested and not _backend_has_server_embedder(palace_path, backend):
        # Refuse a misspelled --model (UnknownEmbeddingModelError) before the
        # open below can create the palace folder, chroma.sqlite3 or a
        # collection. A server embedder's names are its own and skip this.
        _resolve_embedding_model(requested)
    collection = get_collection(
        palace_path,
        collection_name=collection_name,
        create=True,
        backend=backend,
        _skip_identity_check=True,
    )
    core_embedder = _server_embedder_identity(collection) is None
    if requested and core_embedder:
        # Record the model the name embeds with, as the factory resolves it:
        # `--model all-minilm-l6-v2` is minilm. A server embedder's names are
        # its own and are recorded as given.
        target = _resolve_embedding_model(requested)
    if target == (configured or "").strip().lower():
        # Recording the in-use model — probe its dimension (already loaded).
        new = get_embedder_identity()
    elif core_embedder and target == "embeddinggemma2":
        # EmbeddingGemma 2 is recorded by its full identity (model, revision,
        # dimension, modalities), never the bare name: a bare stored
        # "embeddinggemma2" reads as a legacy MiniLM palace. Built from the
        # configured EmbeddingGemma 2 settings without loading the model.
        new = EmbedderIdentity(
            model_name=current_model_name(target),
            dimension=get_embedding_function(model=target).dimension,
        )
    else:
        # Explicit override of a non-configured model: record the name only,
        # never load a foreign model (which can be a large download) just to
        # probe a dimension. The model-name check is the actual protection.
        new = EmbedderIdentity(model_name=target, dimension=0)
    try:
        old = collection.get_stored_embedder_identity()
    except Exception:
        old = None
    old_name = getattr(old, "model_name", "")
    if old is not None and core_embedder:
        # A legacy raw name that stands for the same model is not a swap.
        old_name = _normalize_stored_model_name(old_name)
    if old is not None and old_name != new.model_name and not force:
        raise EmbedderIdentityMismatchError(
            f"palace already records embedder {old.model_name!r}; pass --force to "
            f"overwrite it with {new.model_name!r} (only if the vectors are compatible)"
        )
    collection.set_embedder_identity(new)
    # Reset the per-process validation cache so a re-open re-checks against the
    # newly recorded identity rather than a stale verdict.
    _VALIDATED_IDENTITY.clear()
    return old, new


def get_closets_collection(
    palace_path: str,
    create: bool = True,
    backend: Optional[str] = None,
    *,
    read_only: bool = False,
):
    """Get the closets collection — the searchable index layer."""
    return get_collection(
        palace_path,
        collection_name="mempalace_closets",
        create=create,
        backend=backend,
        **({"read_only": True} if read_only else {}),
    )


_writethrough_attached: set = set()
# The attached-marker lives on the collection object itself: a bare id() can be
# reused by a NEW collection once the old one is collected, which then silently
# skipped its hooks (xreview of #609). The id set is only the fallback for an
# object that refuses attributes.
_KG_WRITE_MARK = "_mempalace_kg_write_attached"
_KG_DELETE_MARK = "_mempalace_kg_delete_attached"
_deletethrough_attached: set = set()  # fallback ids for objects refusing attributes


def _accepts_mark(obj) -> bool:
    try:
        setattr(obj, "_mempalace_kg_mark_probe", True)
        delattr(obj, "_mempalace_kg_mark_probe")
        return True
    except Exception:  # noqa: BLE001
        return False


def _is_marked(collection, mark, fallback: set) -> bool:
    if getattr(collection, mark, False):
        return True
    return id(collection) in fallback and not _accepts_mark(collection)


def _mark(collection, mark, fallback: set) -> None:
    try:
        setattr(collection, mark, True)
    except Exception:  # noqa: BLE001
        fallback.add(id(collection))


# DSN -> monotonic expiry of a CONFIRMED "no AGE graph" probe, so a palace without
# AGE is not probed on every collection; a graph created later is seen after the TTL.
# A probe that could not tell (None) is never cached.
_no_age_graph: dict = {}
_NO_AGE_GRAPH_TTL = 600.0


def _maybe_attach_writethrough(collection, dsn: Optional[str]) -> None:
    """Auto-attach the AGE KG write-through hooks (MEMPALACE_KG_WRITETHROUGH=1)
    and, independently, the delete-through (MEMPALACE_KG_DELETETHROUGH, default
    on, only when the graph already exists; #558).

    Idempotent per side: repeated get_collection() calls never stack hooks.
    Without delete-through the graph accumulates orphan Drawer nodes (one per
    drawer deletion).
    """
    import os as _os

    # Each side is marked separately, on the collection object itself (a bare
    # id() can be reused by a new collection): write-through attaches once;
    # delete-through is retried until it attaches, so a failed graph probe or
    # a graph created later is picked up even when write-through is on.
    write_done = _is_marked(collection, _KG_WRITE_MARK, _writethrough_attached)
    delete_done = _is_marked(collection, _KG_DELETE_MARK, _deletethrough_attached)
    if write_done and delete_done:
        return
    try:
        from ..kg_writethrough import (
            age_graph_exists,
            deletethrough_enabled,
            make_writethrough_from_env,
        )

        if not dsn:
            return
        # Only bootstrap AGE when MENTIONS write-through is requested —
        # queue-only mode (MEMPALACE_KG_EXTRACTION_QUEUE=1) doesn't need
        # the apache_age extension or the graph at all.
        mentions_on = _os.environ.get("MEMPALACE_KG_WRITETHROUGH") in ("1", "true", "yes")
        kg = None
        if mentions_on and not write_done:
            from ..knowledge_graph_age import KnowledgeGraphAGE

            kg = KnowledgeGraphAGE(dsn=dsn)
        # Prefer the batch contract when the backend offers it: the
        # per-drawer hook committed once per MENTION, up to 100,000 fsync
        # round trips per 1000-drawer batch, measured at ~1.2 drawers/s on
        # the palace host (palace-daemon#265). Backends without the batch
        # seam keep the per-drawer path unchanged.
        hook = None
        if write_done:
            pass
        elif hasattr(collection, "set_kg_writethrough_batch"):
            from ..kg_writethrough import make_batch_writethrough_from_env

            hook = make_batch_writethrough_from_env(kg=kg, dsn=dsn)
            if hook is not None:
                collection.set_kg_writethrough_batch(hook)
        if hook is None and not write_done:
            hook = make_writethrough_from_env(kg=kg, dsn=dsn)
            if hook is not None:
                collection.set_kg_writethrough(hook)
        if hook is not None:
            _mark(collection, _KG_WRITE_MARK, _writethrough_attached)
            logger.info(
                "KG write-through attached to collection (AGE entities will be extracted inline)"
            )
        # Delete-through is independent of write-through (#558): whenever
        # MEMPALACE_KG_DELETETHROUGH is on (default) and the graph already
        # exists, deleted drawer ids are QUEUED (one INSERT); the nightly sweep
        # removes their vertices in batches. Never inline: AGE 1.6's DETACH
        # DELETE costs ~16 s per statement on a large graph (#610), and miners
        # delete while holding the mine lock.
        if (
            not delete_done
            and hasattr(collection, "set_kg_deletethrough")
            and deletethrough_enabled()
        ):
            import time as _time

            if _no_age_graph.get(dsn, 0.0) <= _time.monotonic():
                _no_age_graph.pop(dsn, None)
                found = age_graph_exists(dsn)
                if found is True:
                    from ..kg_delete_queue import make_queued_deletethrough

                    collection.set_kg_deletethrough(
                        make_queued_deletethrough(
                            dsn, table=getattr(collection, "table_name", None)
                        )
                    )
                    _mark(collection, _KG_DELETE_MARK, _deletethrough_attached)
                    logger.info(
                        "KG delete-through attached to collection "
                        "(deleted drawer ids are queued for the graph sweep)"
                    )
                elif found is False:
                    _no_age_graph[dsn] = _time.monotonic() + _NO_AGE_GRAPH_TTL
    except Exception as e:
        logger.debug("KG write-through not attached: %s", e)
