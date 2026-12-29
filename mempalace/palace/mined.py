# Loaded into mempalace.palace via exec (see __init__.py). Not a standalone module.
if __name__ != "mempalace.palace":
    raise ImportError(f"{__name__} is an implementation fragment; import mempalace.palace")


def _metadata_matches_extract_mode(meta: dict, extract_mode: Optional[str]) -> bool:
    """Scope a drawer to a convo-miner extraction mode.

    A missing ``extract_mode`` is treated as a legacy exchange-mode row
    ONLY when the drawer is otherwise convo_miner's own (no ``ingest_mode``
    at all -- pre-``ingest_mode``-schema convo drawers -- or the convo
    miner's own ``"convos"`` tag). A drawer from a different producer that
    never set ``extract_mode`` because it was never meant to carry one --
    e.g. the sweeper's ``ingest_mode="sweep"`` rows -- must not match: the
    legacy-compat rule otherwise scoops every sweeper drawer for a shared
    transcript into convo_miner's default "exchange" purge/idempotency
    scope and silently deletes them on the very next re-mine (#104).
    """
    if extract_mode is None:
        return True
    stored_mode = meta.get("extract_mode")
    if stored_mode == extract_mode:
        return True
    if stored_mode is not None:
        return False
    return extract_mode == "exchange" and meta.get("ingest_mode") in (None, "convos")


def _source_manifest(
    collection, extract_mode: Optional[str], source_files=None, strict: bool = False
) -> dict:
    """Manifest rows for ``extract_mode`` (postgres, #575), or ``{}`` when there is none.

    The convo miner writes one row per source after a pass has filed every chunk, and
    from then on leaves unchanged drawers' ``source_mtime``/``chunk_total`` alone. So a
    current row is the record of the last complete pass, and readers prefer it to the
    per-drawer groups. Any failure reads as "no manifest", falling back to the drawers;
    with ``strict`` it raises :class:`MinedSetUnavailable`, for a reader that must not take
    a failed read for "never mined".
    """
    if extract_mode is None or getattr(collection, "supports_source_manifest", False) is not True:
        return {}
    try:
        files = list(source_files) if source_files is not None else None
        return collection.manifest_get(extract_mode, files) or {}
    except Exception as exc:
        if strict:
            raise MinedSetUnavailable(f"could not read the source manifest ({exc!r})") from exc
        logger.debug("source manifest read failed; using the drawer groups", exc_info=True)
        return {}


def _manifest_mtime(row, extract_mode: Optional[str] = None) -> Optional[float]:
    """The row's mtime when it is at the current schema and has one, else ``None``.

    In the exchange scope a row written by an older chunker is stale too (upstream #2591), like a drawer, so the
    file re-mines once and the new row records the current ``convo_chunker_version``.
    """
    if not isinstance(row, dict) or int(row.get("normalize_version") or 0) < NORMALIZE_VERSION:
        return None
    if (
        extract_mode == "exchange"
        and int(row.get("convo_chunker_version") or 1) < CONVO_CHUNKER_VERSION
    ):
        return None
    mtime = row.get("source_mtime")
    return float(mtime) if mtime is not None else None


def _meta_is_current(meta: dict, extract_mode: Optional[str]) -> bool:
    """True when a drawer was filed by the current pipeline for its scope.

    Pre-v2 drawers have no ``normalize_version`` and count as stale. In the
    exchange scope a missing ``convo_chunker_version`` is stale too, so a
    chunker fix re-mines conversation files without touching project files.
    """
    if meta.get("normalize_version", 1) < NORMALIZE_VERSION:
        return False
    if extract_mode == "exchange":
        return meta.get("convo_chunker_version", 1) >= CONVO_CHUNKER_VERSION
    return True


# Every metadata key the mined-set checks below read.
_MINED_SCAN_KEYS = (
    "source_file",
    "source_mtime",
    "chunk_total",
    "extract_mode",
    "ingest_mode",
    "normalize_version",
    "convo_chunker_version",
    "content_hash",
    "wing",
)


class MinedSetUnavailable(RuntimeError):
    """The palace could not be read to learn which sources are already filed.

    Raised instead of returning a partial registry: an incomplete one reads as
    "not mined yet" and "no duplicate", which cannot be told apart from a
    complete answer, so a mine would re-file sources or write duplicates blind.
    """


def _fast_collection_metadata(collection, keys, require_key=None, equals=None):
    """Chroma's one-pass sqlite metadata stream, or ``None`` for other backends.

    Paging ``get(limit, offset)`` costs a SQL ``OFFSET`` per page, which
    re-walks every skipped row, and ``count()`` on a fresh client loads the
    whole HNSW index first: on a 360k-drawer palace one such scan took 138 s,
    and it grows with the square of the palace.
    """
    from ..backends.chroma import ChromaCollection

    inner = collection._inner if isinstance(collection, EmbeddingCollection) else collection
    if isinstance(inner, ChromaCollection):
        if equals is None:
            return inner.iter_metadata(keys, require_key=require_key)
        return inner.iter_metadata(keys, require_key=require_key, equals=equals)
    return None


def _scan_collection_metadata(collection, keys, absorb, reset, require_key=None) -> None:
    """Feed every drawer's metadata to ``absorb``: completely, or raise.

    The fast sqlite read goes first. If it fails partway, what it gathered is
    discarded through ``reset`` and the collection is paged instead, where
    ``require_key`` is only a hint the caller re-checks. If paging fails too,
    :class:`MinedSetUnavailable` stops the caller.
    """
    from ..backends.chroma import MetadataRecoveryPending

    fast = _fast_collection_metadata(collection, keys, require_key)
    if fast is not None:
        try:
            for meta in fast:
                absorb(meta)
            return
        except MetadataRecoveryPending:
            logger.debug("metadata recovery pending; paging through the collection instead")
            reset()
        except Exception:
            logger.warning(
                "sqlite metadata scan failed; paging through the collection instead",
                exc_info=True,
            )
            reset()
    try:
        for meta in _paged_metadata(collection):
            absorb(meta)
    except Exception as exc:
        raise MinedSetUnavailable(
            "could not read which sources are already mined; stopping rather than "
            f"mining against an incomplete registry ({exc!r})"
        ) from exc


def _indexed_scope(collection) -> bool:
    """True where a per-file lookup is one indexed query at any list size: postgres with the
    ``metadata->>'source_file'`` index. Without that index each lookup is a full scan (#567)."""
    from ..backends.postgres import PostgresCollection

    inner = collection._inner if isinstance(collection, EmbeddingCollection) else collection
    return isinstance(inner, PostgresCollection) and inner.has_source_file_index()


def _paged_metadata(collection):
    total = collection.count()
    offset = 0
    while offset < total:
        batch = collection.get(limit=1000, offset=offset, include=["metadatas"])
        yield from batch["metadatas"]
        if not batch["ids"]:
            break
        offset += len(batch["ids"])


def file_already_mined(
    collection,
    source_file: str,
    check_mtime: bool = False,
    extract_mode: Optional[str] = None,
) -> bool:
    """Check if a file has already been filed in the palace.

    Returns False (so the file gets re-mined) when:
      - no drawers exist for this source_file
      - the stored `normalize_version` is missing or older than the current
        schema (triggers silent rebuild after a normalization upgrade), or,
        for extract_mode="exchange", the stored `convo_chunker_version` is
        missing or older than CONVO_CHUNKER_VERSION
      - `check_mtime=True` and the file's mtime differs from the stored one

    When check_mtime=True (used by the project miner, and by the convo
    miner's in-lock recheck), also re-mines on content change. Conversation
    transcripts are NOT assumed immutable: a Claude Code session keeps
    appending to its own file while active, and /compact or /clear can
    rewrite one in place. The convo miner's bulk skip-check uses
    prefetch_mined_set()'s stored mtimes instead of calling this function
    per file (same mtime-aware decision, without the O(n) per-file query
    cost); this function's check_mtime=True path remains its per-file,
    lock-held race-condition recheck. The project miner skips a file
    without calling this only when prefetch_complete_mtimes() proves this
    would return True.

    When extract_mode is set (used by convo miner), idempotency is scoped to
    that extraction mode so exchange-mode and general-mode drawers can coexist
    for the same source transcript. Legacy drawers without extract_mode are
    treated as exchange-mode drawers.

    A drawer whose metadata carries ``chunk_total`` (see #21) is only
    counted toward a match once its stored_mtime group has accumulated at
    least that many drawers -- guarding against a mid-file crash between
    upsert batches, where the surviving drawers share the current mtime
    (the file itself was never touched) but are short of the full set. A
    drawer with no ``chunk_total`` (legacy rows, or a single-shot
    ``add_drawer()`` call with no partial-batch risk) is trusted on its own,
    exactly as before.
    """
    # The file that holds source_file now: a transcript moved to <session>.jsonl.zst keeps its .jsonl identity.
    from ..compressed_source import source_mtime as _source_mtime

    try:
        # Under the additive-mining model, a single ``source_file`` can have
        # multiple ``parent_drawer_id`` groups in the palace — one per
        # mining pass — each with its own stored ``source_mtime`` and
        # ``normalize_version``. The function must return True if ANY stored
        # group is current (matching version + matching mtime when checked),
        # because ChromaDB's ``get(..., limit=1)`` has undefined ordering
        # across multiple matching rows: a ``limit=1`` shortcut picks
        # whichever row ChromaDB orders first and only checks that one,
        # causing spurious re-mines whenever the stale group is returned.
        # Iterating via the same paginated pattern used in the
        # extract_mode-is-set branch lets the function short-circuit on the
        # first matching group regardless of ordering.
        manifest = _source_manifest(collection, extract_mode, [source_file]).get(source_file)
        manifest_mtime = _manifest_mtime(manifest, extract_mode)
        if manifest_mtime is not None:
            if not check_mtime:
                return True
            return abs(manifest_mtime - _source_mtime(source_file)) < 0.001
        current_mtime = _source_mtime(source_file) if check_mtime else None
        offset = 0
        # Tracks, per matching stored_mtime group, how many drawers have
        # been seen so far toward that group's own chunk_total (#21).
        group_counts: dict = {}
        # By literal source_key, then the literal path for rows with no key (written before keys), as main
        # reads them: a file whose path the write boundary rewrote is found by its key, and a row under the path
        # with another key is another file's (row c06dd30a; Sen 02:41; xreview r2 on #815). A keyless row under a
        # path holding a placeholder is a legacy row of an unknown file and proves nothing (xreview r5 on #815).
        from mempalace.ids import source_key
        from mempalace.redact import holds_redaction

        key = source_key(source_file)
        reads = [({"source_key": key}, True)]
        if not holds_redaction(source_file):
            reads.append(({"source_file": source_file}, False))
        seen_ids: set = set()
        where, keyed = reads.pop(0)
        while True:
            results = collection.get(
                where=where,
                limit=1000,
                offset=offset,
                include=["metadatas"],
            )
            ids = results.get("ids") or []
            metadatas = results.get("metadatas") or []
            for rid, meta in zip(ids, metadatas):
                meta = meta or {}
                if rid in seen_ids or (not keyed and meta.get("source_key") not in (None, key)):
                    continue
                seen_ids.add(rid)
                # extract_mode scoping (was the existing ``else`` branch):
                if extract_mode is not None and not _metadata_matches_extract_mode(
                    meta, extract_mode
                ):
                    continue
                if not _meta_is_current(meta, extract_mode):
                    continue
                if not check_mtime:
                    return True
                stored_mtime = meta.get("source_mtime")
                if stored_mtime is None:
                    continue
                if abs(float(stored_mtime) - current_mtime) >= 0.001:
                    continue
                chunk_total = meta.get("chunk_total")
                if chunk_total is None:
                    # No completion marker on this drawer — can't verify
                    # completeness for its group, trust the match as before.
                    return True
                seen = group_counts.get(stored_mtime, 0) + 1
                group_counts[stored_mtime] = seen
                if seen >= chunk_total:
                    return True
            if not ids:
                if not reads:
                    break
                where, keyed = reads.pop(0)
                offset = 0
                continue
            offset += len(ids)
        return False
    except Exception:
        return False


def _iter_scoped_metadata(collection, where: dict, page_size: int = 1000):
    """Yield pages of the metadata of every drawer matching ``where``.

    Pages, like the whole-palace scan, so memory holds one page however
    large the scope: ``get_all_metadata`` returns the whole match as one
    list, which for a 217K-drawer wing peaked at 820 MB against the full
    scan's 204 MB (measured on the postgres palace, 2026-10-15). On the
    postgres backend ``wing`` is a btree column and ``source_file`` an
    expression index (#567); without that index a ``source_file`` lookup
    was about 24 s on a 1.16M-drawer palace.
    """
    offset = 0
    while True:
        batch = collection.get(where=where, limit=page_size, offset=offset, include=["metadatas"])
        if not batch["ids"]:
            return
        yield batch["metadatas"]
        offset += len(batch["ids"])


# Above this many candidate files, one filtered get costs more round trips
# than a full paginated scan, so the scoped path below stops paying off.
_PREFETCH_SCOPE_THRESHOLD = 50


def prefetch_mined_set(
    collection,
    extract_mode: Optional[str] = None,
    source_files: Optional[Iterable[str]] = None,
    seen: Optional[set] = None,
    strict: bool = False,
    by_key: bool = False,
) -> dict[str, Optional[float]]:
    """Pre-fetch source_file -> stored source_mtime for files already mined
    at the current NORMALIZE_VERSION, in one bulk pass instead of one
    ChromaDB query per file.

    Return type is a dict rather than a bare set so callers get mtime
    awareness "for free": conversation transcripts are not immutable once
    mined (a Claude Code session keeps appending to the same file while
    active, and /compact or /clear can rewrite one in place), so "we've
    seen this source_file before" is not sufficient to skip it -- the caller
    must also confirm its current on-disk mtime still matches what was
    stored. `if src in mined_set` still means the same thing as the old
    set-based return (dict `in` checks keys); a caller that wants staleness
    detection reads `mined_set[src]` and compares against
    os.path.getmtime(src) itself. `None` means either no mtime was ever
    stored (drawers written before this field existed) or getmtime failed
    when the drawer was written -- both should be treated as stale.

    When extract_mode is set, mirrors file_already_mined(..., extract_mode=...)
    so conversation mines skip per extraction mode rather than per source file.

    Completeness mirrors :func:`file_already_mined`'s ``chunk_total`` rule
    (#2183): a source that only has a mid-file partial (surviving drawers
    share the current mtime but are short of ``chunk_total``) is **omitted**
    from the result so the bulk skip path re-mines instead of permanently
    stranding the missing exchanges. Drawers with no ``chunk_total``
    (legacy rows, registry sentinels) are trusted on their own, as before.

    The convo miner walks thousands of transcript files; per-file
    `collection.get(where={"source_file": X})` costs ~2s on a 150k-drawer
    palace, making a 2000-file sweep take >1h of pure skip-checking. This
    helper drops that to a single paginated scan plus O(1) lookups.

    ``source_files`` scopes the answer to those paths: one ``source_file``
    lookup each instead of the whole-palace scan. The scan
    pays for every drawer in every wing whatever the target, so a one-file
    drain mine spent 5-10 minutes in it (#548). The
    result is exactly the full scan's, restricted to ``source_files``.

    When `source_files` is given and holds at most `_PREFETCH_SCOPE_THRESHOLD`
    paths, the caller already knows the only source_file values that could
    possibly match, so a paged `where={"source_file": {"$in": ...}}` get()
    replaces the full-collection scan. On a one-file mine of a 660k-drawer
    palace that mtime scan was about 42% of the mine; the content-hash scan
    was the rest, and it stays unscoped because a stored hash can be several
    comma-joined values. Above the threshold, or when source_files is
    omitted, the behaviour is unchanged: a bulk sweep still benefits more
    from one full scan than from many filtered queries.

    ``seen``, when given, receives every source that has any row in the
    extract-mode scope, current or not: an older normalize or chunker
    version, a partial pass short of ``chunk_total``, or a manifest row. It
    lets a reader tell "never mined" from "mined, but not by a complete
    current pass" from the same single read, without a second query.

    ``strict`` raises :class:`MinedSetUnavailable` when the source manifest
    cannot be read, instead of answering from the drawers alone.

    ``by_key`` (needs ``source_files``) finds each file's drawers by their
    ``source_key`` instead of their stored path, which the write boundary may
    have rewritten: :func:`file_already_mined`'s keyed read, in bulk. Rows
    with no key are not counted.
    """
    # Per source_file: per stored_mtime group → count + optional chunk_total.
    # A source is only "mined" once some group is complete.
    # Per source_file: per stored_mtime group → count + optional chunk_total.
    # A source is only "mined" once some group is complete.
    groups: dict[str, dict] = {}
    if source_files is not None:
        source_files = list(
            dict.fromkeys(source_files)
        )  # read twice: here and the manifest overlay
    keys: dict[str, str] = {}
    if by_key:
        from ..ids import source_key

        keys = {source_key(src): src for src in source_files}

    def _absorb(meta):
        meta = meta or {}
        src = keys.get(meta.get("source_key")) if by_key else meta.get("source_file")
        if not src:
            return
        if not _metadata_matches_extract_mode(meta, extract_mode):
            return
        if seen is not None:
            seen.add(src)
        if not _meta_is_current(meta, extract_mode):
            return
        stored_mtime = meta.get("source_mtime")
        mtime_key = float(stored_mtime) if stored_mtime is not None else None
        entry = groups.setdefault(src, {}).setdefault(mtime_key, {"count": 0, "chunk_total": None})
        entry["count"] += 1
        chunk_total = meta.get("chunk_total")
        if chunk_total is not None:
            try:
                entry["chunk_total"] = int(chunk_total)
            except (TypeError, ValueError):
                pass

    def _reset():
        groups.clear()
        if seen is not None:
            seen.clear()

    def _scan_all():
        scan_keys = _MINED_SCAN_KEYS + (("source_key",) if by_key else ())
        _scan_collection_metadata(collection, scan_keys, _absorb, _reset)

    # Scoped per-file lookups (fork #566) whenever the caller names its files, up to upstream's threshold (#2567);
    # above it one full metadata stream beats many filtered queries. On postgres a per-file lookup is an indexed
    # query, so it stays scoped at any size.
    scoped = source_files is not None and (
        len(source_files) <= _PREFETCH_SCOPE_THRESHOLD or _indexed_scope(collection)
    )
    if scoped:
        try:
            lookups = (
                [{"source_key": key} for key in keys]
                if by_key
                else [{"source_file": src} for src in source_files]
            )
            for where in lookups:
                for page in _iter_scoped_metadata(collection, where):
                    for meta in page:
                        _absorb(meta)
        except Exception:
            logger.warning("prefetch_mined_set: scoped fetch failed; scanning")
            _reset()
            _scan_all()
    else:
        # Raises MinedSetUnavailable rather than returning a partial registry (upstream #2593).
        _scan_all()

    mined: dict[str, Optional[float]] = {}
    for src, by_mtime in groups.items():
        for mtime_key, entry in by_mtime.items():
            chunk_total = entry["chunk_total"]
            if chunk_total is None:
                # Legacy / registry: no completion marker — trust membership.
                mined[src] = mtime_key
                break
            if entry["count"] >= chunk_total:
                mined[src] = mtime_key
                break
    # A current manifest row is the last complete pass, and outranks the drawer groups.
    for src, row in _source_manifest(collection, extract_mode, source_files, strict).items():
        if seen is not None:
            seen.add(src)
        manifest_mtime = _manifest_mtime(row, extract_mode)
        if manifest_mtime is not None:
            mined[src] = manifest_mtime
    return mined


# The keys file_already_mined() reads when called without an extract_mode.
_PROJECT_MINED_KEYS = (
    "source_file",
    "source_mtime",
    "chunk_total",
    "normalize_version",
    "source_key",
)


def _is_plain_number(value) -> bool:
    # NaN compares unequal to itself and would never prove a match.
    return isinstance(value, (int, float)) and value == value


def prefetch_complete_mtimes(collection, source_files) -> Optional[dict[str, tuple]]:
    """``source_file -> stored mtimes of its complete drawer groups``, in one
    sqlite pass, for the project miner's skip check (#2684).

    ``file_already_mined(collection, src, check_mtime=True)`` costs one
    ``get(where={"source_file": src})`` per file, ~0.1 s on a 1M-drawer
    palace, which made a no-op mine of a 1.4k-file project take minutes.
    A source is listed here only when its stored drawers prove that call
    would return True for a matching on-disk mtime: some ``source_mtime``
    group at the current ``normalize_version`` either has a drawer with no
    ``chunk_total`` or holds at least the largest ``chunk_total`` any of
    its drawers names. A source with a value that check could not compare
    (a non-numeric ``normalize_version``, ``source_mtime`` or
    ``chunk_total``) is left out, since there it returns False. A source
    missing from the result is not "not mined": the caller asks
    ``file_already_mined()`` as before.

    Only ``source_files`` are tracked. Returns ``None`` on backends without
    Chroma's sqlite stream, or when the stream fails, so the caller keeps
    the per-file check for every file.
    """
    rows = _fast_collection_metadata(collection, _PROJECT_MINED_KEYS, require_key="source_file")
    if rows is None:
        return None
    wanted = set(source_files)
    # a row under a path with another path's key is that other file's (a stored, redacted form): it proves nothing
    # for this path, as in file_already_mined (row c06dd30a; xreview r3 on #815); nor does a keyless row under a
    # path holding a placeholder (xreview r5 on #815). It reads by the stored path: a row stored under a redacted
    # form is not counted here, and its file falls back to file_already_mined.
    from ..ids import source_key
    from ..redact import holds_redaction

    wanted_keys = {src: source_key(src) for src in wanted}
    # Per source_file: stored mtime -> [drawer count, largest chunk_total,
    # whether some drawer has no chunk_total].
    groups: dict[str, dict] = {}
    unprovable: set = set()
    from ..backends.chroma import MetadataRecoveryPending

    try:
        for meta in rows:
            meta = meta or {}
            src = meta.get("source_file")
            if src not in wanted or src in unprovable:
                continue
            if meta.get("source_key") != wanted_keys[src] and (
                meta.get("source_key") is not None or holds_redaction(src)
            ):
                continue
            version = meta.get("normalize_version", 1)
            stored_mtime = meta.get("source_mtime")
            chunk_total = meta.get("chunk_total")
            if not (
                _is_plain_number(version)
                and (stored_mtime is None or _is_plain_number(stored_mtime))
                and (chunk_total is None or _is_plain_number(chunk_total))
            ):
                unprovable.add(src)
                groups.pop(src, None)
                continue
            if version < NORMALIZE_VERSION or stored_mtime is None:
                # file_already_mined() skips this drawer without counting it.
                continue
            entry = groups.setdefault(src, {}).setdefault(stored_mtime, [0, 0, False])
            entry[0] += 1
            if chunk_total is None:
                entry[2] = True
            else:
                entry[1] = max(entry[1], chunk_total)
    except MetadataRecoveryPending:
        logger.debug("metadata recovery pending; checking each file on its own")
        return None
    except Exception:
        logger.warning("sqlite metadata scan failed; checking each file on its own", exc_info=True)
        return None
    complete: dict[str, tuple] = {}
    for src, by_mtime in groups.items():
        mtimes = tuple(
            float(mtime)
            for mtime, (count, largest, untracked) in by_mtime.items()
            if untracked or count >= largest
        )
        if mtimes:
            complete[src] = mtimes
    return complete


def prefetch_content_hashes(
    collection,
    extract_mode: Optional[str] = None,
    wing: Optional[str] = None,
) -> dict[tuple[str, str], str]:
    """Pre-fetch (wing, content_hash) -> source_file for drawers already
    filed at the current NORMALIZE_VERSION, in one bulk pass.

    Repeated exports from Claude/ChatGPT land under a new filename each run
    (timestamped bundle, regenerated slug, etc.) even when the conversation
    itself hasn't changed. `prefetch_mined_set` only recognizes a file as
    already-mined by its exact path, so the same conversation re-exported
    under a new path always looked "new" and got re-mined as a duplicate
    drawer. This does the same bulk scan but keyed on the SHA-256 of the
    normalized transcript text, so the convo miner can recognize "this exact
    conversation is already filed under a different path" and skip it.

    Keyed by (wing, content_hash) rather than content_hash alone — mining
    the same transcript into a second wing is a deliberate re-file, not a
    duplicate, and should produce real drawers in that wing rather than
    just the registry sentinel.

    A drawer's ``content_hash`` metadata may hold several comma-joined
    SHA-256 hashes: a privacy-export bundle normalizes to one conversation
    per drawer set, but the hash is computed per conversation so that a
    re-export with one new conversation added doesn't change the hash of
    the ones that didn't. Only the first source_file seen for a given
    (wing, hash) pair is kept — good enough to detect and skip a repeat,
    the point is not to track every alias.

    ``wing`` scopes the answer to that wing: one paged fetch of the wing
    instead of the whole-palace scan. Every key is ``(wing, hash)``,
    so a miner filing into one wing can never match another wing's drawers.
    The result is exactly the full scan's keys for that wing.

    Deliberately NOT scoped by candidate source_files the way
    prefetch_mined_set is: a stored `content_hash` can hold several
    comma-joined hashes (one privacy-export bundle drawer covers several
    conversations), so a `where`-filtered query can only match a document
    whose entire stored value equals one candidate hash and would silently
    miss any bundle row. An incomplete result here is worse than none,
    because a caller reading the returned dict has no way to tell "no
    duplicate" from "the query couldn't see this row". Narrowing this scan
    correctly needs either a schema change (one hash per metadata field
    instead of a joined list) or a second index; out of scope for the fix
    that scoped prefetch_mined_set. See test_mine_convos_skips_same_content_
    under_new_filename and test_mine_convos_skips_same_conversation_within_
    re_exported_bundle, which a source_files-scoped or skipped version of
    this function broke.
    """
    hashes: dict[tuple[str, str], str] = {}

    def _absorb(meta):
        meta = meta or {}
        content_hash_field = meta.get("content_hash")
        src = meta.get("source_file")
        drawer_wing = meta.get("wing")
        if not content_hash_field or not src or not drawer_wing:
            return
        if wing is not None and drawer_wing != wing:
            return
        if not _metadata_matches_extract_mode(meta, extract_mode):
            return
        if not _meta_is_current(meta, extract_mode):
            return
        for content_hash in content_hash_field.split(","):
            key = (drawer_wing, content_hash)
            if content_hash and key not in hashes:
                hashes[key] = src

    if wing is not None:
        try:
            for page in _iter_scoped_metadata(collection, {"wing": wing}):
                for meta in page:
                    _absorb(meta)
            return hashes
        except Exception:
            logger.warning("prefetch_content_hashes: wing-scoped fetch failed; scanning")
            hashes.clear()
    # Only drawers carrying a content_hash can match, and on Chroma the (key, string_value) index finds them without
    # reading the rest. Raises MinedSetUnavailable rather than returning a partial dict (upstream #2593).
    _scan_collection_metadata(
        collection, _MINED_SCAN_KEYS, _absorb, hashes.clear, require_key="content_hash"
    )
    return hashes
