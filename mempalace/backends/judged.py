"""Judged-class keys survive a write that replaces a drawer's metadata (#639).

A triage run flags a drawer by merging three keys into its metadata (``judged_class``,
``judged_at``, ``judges``; docs/designs/judged-drawer-classes.md). A re-mine re-files the
drawer under the same id with metadata built from the source alone, and a replacing upsert
would drop the flag: a drawer hidden as chatter or stale comes back into search.

The rule, the same on every backend:

1. Each key in :data:`CARRIED_KEYS` that the existing row has and the incoming metadata does
   not set is carried forward. A key the incoming metadata sets wins.
2. When the document changes under a judged drawer and the write brings no new verdict (its
   ``judged_at`` is absent or the same as the stored one), the old verdict no longer covers
   the text: :data:`REJUDGE_KEY` is set to the ``judged_at`` it no longer covers. The flag
   itself stays (a ``secret`` flag keeps the drawer on the secret report).

A drawer needs a re-judge while ``judged_rejudge`` equals its ``judged_at``
(:func:`needs_rejudge`). A later verdict writes a new ``judged_at``, so the mark goes stale
by itself and no write has to delete it.

The postgres backend applies the same rule in its upsert statement; this module is the
reference the other backends call and the tests compare against. Chroma keeps omitted keys on
upsert by itself, so the flag survives there; it does not set the re-judge mark (bound stated in
the change's fork-change entry).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

JUDGED_KEYS = ("judged_class", "judged_at", "judges")
REJUDGE_KEY = "judged_rejudge"
CARRIED_KEYS = JUDGED_KEYS + (REJUDGE_KEY,)


def carry_judged(
    prev_meta: Optional[dict],
    prev_doc: Optional[str],
    new_meta: Optional[dict],
    new_doc: Optional[str],
) -> dict:
    """The metadata to store when ``new_meta``/``new_doc`` replace an existing row.

    ``prev_meta`` is None (or empty) when no row exists; ``new_meta`` is then returned as a copy.
    """
    merged = dict(new_meta or {})
    prev = prev_meta or {}
    if not any(key in prev for key in CARRIED_KEYS):
        return merged
    for key in CARRIED_KEYS:
        if key in prev and key not in merged:
            merged[key] = prev[key]
    if (
        "judged_class" in prev
        and prev_doc != new_doc
        and merged.get("judged_at") == prev.get("judged_at")
    ):
        merged[REJUDGE_KEY] = prev.get("judged_at", "")
    return merged


def needs_rejudge(meta: Optional[dict]) -> bool:
    """True when a judged drawer's text changed after its verdict (see the module docstring)."""
    if not isinstance(meta, dict) or "judged_class" not in meta or REJUDGE_KEY not in meta:
        return False
    return meta[REJUDGE_KEY] == meta.get("judged_at", "")


def _rows(result: Any) -> tuple:
    """``(ids, documents, metadatas)`` of a ``get`` answer, a GetResult or a plain dict."""
    if isinstance(result, dict):
        return (
            result.get("ids") or [],
            result.get("documents") or [],
            result.get("metadatas") or [],
        )
    return (
        getattr(result, "ids", None) or [],
        getattr(result, "documents", None) or [],
        getattr(result, "metadatas", None) or [],
    )


def snapshot_judged(collection: Any, where: dict, page: int = 1000) -> dict:
    """The judged rows matching ``where``, as ``{id: (document, metadata)}``, read before a purge.

    A miner that deletes a source's drawers and files them again (a purge, then an insert)
    leaves the backends' upsert nothing to carry from. It reads this snapshot first and passes it
    to :func:`carry_from_snapshot` for the fresh rows. Metadata is read page by page; documents
    only for the rows that carry a judged key, so a source with no flag costs one metadata read.
    A read that fails raises: the caller must not purge then.
    """
    flagged: list = []
    offset = 0
    while True:
        ids, _docs, metas = _rows(
            collection.get(where=where, include=["metadatas"], limit=page, offset=offset)
        )
        if len(metas) != len(ids):
            # An answer whose metadata does not line up with its ids proves nothing about the rows it
            # left out: no snapshot, so the caller purges nothing (xreview r1 of #752).
            raise ValueError("judged snapshot: metadata does not line up with ids")
        for rid, meta in zip(ids, metas):
            if meta and any(key in meta for key in CARRIED_KEYS):
                flagged.append(rid)
        if len(ids) < page:
            break
        offset += page
    if not flagged:
        return {}
    ids, docs, metas = _rows(collection.get(ids=flagged, include=["documents", "metadatas"]))
    if len(docs) != len(ids) or len(metas) != len(ids) or set(ids) != set(flagged):
        # Every flagged row must come back whole: a row missing here would be purged with its flag.
        raise ValueError("judged snapshot: a flagged row did not come back whole")
    return {rid: (docs[i], metas[i]) for i, rid in enumerate(ids)}


def source_ids(collection: Any, where: dict, page: int = 1000) -> list:
    """Every id matching ``where``, read page by page; raises when an answer does not line up."""
    out: list = []
    offset = 0
    while True:
        ids, _docs, metas = _rows(
            collection.get(where=where, include=["metadatas"], limit=page, offset=offset)
        )
        if len(metas) != len(ids):
            raise ValueError("source ids: metadata does not line up with ids")
        out.extend(ids)
        if len(ids) < page:
            return out
        offset += page


def source_row_ids(
    collection: Any, source_file: str, page: int = 1000, key: Optional[str] = None
) -> list:
    """Every id of ``source_file``'s drawers, by literal reads only (row c06dd30a; Sen 02:41): the rows whose
    ``source_key`` is this path's, and the rows stored under the path itself with no ``source_key`` (written
    before it existed; read as main reads them). A row stored under the path with another key is another file's
    (one named as this path's redacted form would be, xreview r2 on #815) and is left out. A keyless row under a
    path holding a redaction placeholder is a legacy row of an unknown file, even when this file is named so
    (xreview r5 on #815): it is not found here, and :func:`legacy_stored_form_count` counts it. Raises when an
    answer does not line up. ``key`` is a stored ``source_key`` to select by in place of this path's own (a caller
    that holds only the stored, possibly redacted path and its row's key: closet regeneration, CodeRabbit 5058812937
    on #822); the keyless read still goes by the literal path, never by a placeholder one."""
    from ..ids import source_key
    from ..redact import holds_redaction

    key = key or source_key(source_file)
    out: list = []
    seen: set = set()
    reads = [({"source_key": key}, lambda m: True)]
    if not holds_redaction(source_file):
        reads.append(({"source_file": source_file}, lambda m: m.get("source_key") is None))
    for where, mine in reads:
        offset = 0
        while True:
            ids, _docs, metas = _rows(
                collection.get(where=where, include=["metadatas"], limit=page, offset=offset)
            )
            if len(metas) != len(ids):
                raise ValueError("source row ids: metadata does not line up with ids")
            for i, m in zip(ids, metas):
                if i not in seen and mine(m or {}):
                    seen.add(i)
                    out.append(i)
            if len(ids) < page:
                break
            offset += page
    return out


def legacy_stored_form_count(collection: Any, source_file: str, page: int = 1000) -> int:
    """How many rows are stored under ``source_file``'s redacted form with no ``source_key``: written before the
    key existed, by this file or by any other whose path redacts the same, so never deleted by guess (Sen 02:41);
    the miner reports the count. A read that feeds no delete. 0 for a path the boundary stores as is, unless that
    path itself holds a placeholder (a file named as another's stored form, xreview r5 on #815)."""
    from ..redact import holds_redaction, stored_identity

    stored = stored_identity("source_file", source_file)
    if stored == source_file and not holds_redaction(stored):
        return 0
    count = 0
    offset = 0
    while True:
        ids, _docs, metas = _rows(
            collection.get(
                where={"source_file": stored}, include=["metadatas"], limit=page, offset=offset
            )
        )
        if len(metas) != len(ids):
            raise ValueError("legacy count: metadata does not line up with ids")
        count += sum(1 for m in metas if "source_key" not in (m or {}))
        if len(ids) < page:
            return count
        offset += page


def carry_from_snapshot(snapshot: dict, ids: list, documents: list, metadatas: list) -> list:
    """Apply :func:`carry_judged` to fresh rows whose id is in a :func:`snapshot_judged` answer.

    Rows whose id is not in the snapshot pass through unchanged, and so does the whole batch when
    the snapshot is empty. A chunk that no longer exists has no fresh row and gets nothing.
    """
    if not snapshot and len(set(ids)) == len(ids):
        return metadatas
    state = dict(
        snapshot
    )  # stored rows, then each write of this batch: a repeated id carries in order
    out = []
    for rid, doc, meta in zip(ids, documents, metadatas):
        if rid in state:
            prev_doc, prev_meta = state[rid]
            merged = carry_judged(prev_meta, prev_doc, meta, doc)
        else:
            merged = meta
        state[rid] = (doc, merged)
        out.append(merged)
    return out


def carry_judged_batch(
    collection: Any,
    ids: list,
    documents: list,
    metadatas: Optional[list],
    normalize: Optional[Callable[[Any], str]] = None,
) -> Optional[list]:
    """Apply :func:`carry_judged` to a write batch against the rows ``collection`` holds now.

    For backends whose upsert replaces metadata wholesale. One ``get`` by id; rows that do not
    exist yet pass through unchanged. Returns ``metadatas`` itself when no stored row carries a
    judged key, so an ordinary first mine pays one lookup and no copy.

    ``normalize`` is the backend's own storage cleaning (NUL bytes, lone surrogates): the incoming
    text is compared as it will be stored, so text the backend stores unchanged is not marked.
    An id repeated in the batch carries from its earlier occurrence, as a sequential write would.
    The caller validates batch lengths first.
    """
    if not ids:
        return metadatas
    existing = collection.get(ids=list(ids), include=["documents", "metadatas"])
    found = {
        rid: (
            existing.documents[i] if existing.documents else None,
            existing.metadatas[i] if existing.metadatas else None,
        )
        for i, rid in enumerate(existing.ids or [])
    }
    repeated = len(set(ids)) != len(ids)
    if not repeated and not any(
        meta and any(key in meta for key in CARRIED_KEYS) for _doc, meta in found.values()
    ):
        return metadatas
    out = []
    for index, rid in enumerate(ids):
        new_meta = metadatas[index] if metadatas is not None else None
        new_doc = normalize(documents[index]) if normalize else documents[index]
        if rid in found:
            prev_doc, prev_meta = found[rid]
            merged = carry_judged(prev_meta, prev_doc, new_meta, new_doc)
        else:
            merged = dict(new_meta or {})
        # Every write of this batch is the stored row for a later occurrence of its id, the
        # first one included (a verdict it brings is carried), as a sequential write would be.
        found[rid] = (new_doc, merged)
        out.append(merged)
    return out
