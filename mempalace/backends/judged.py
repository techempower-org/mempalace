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
    if not any(meta and any(key in meta for key in CARRIED_KEYS) for _doc, meta in found.values()):
        return metadatas
    out = []
    for index, rid in enumerate(ids):
        new_meta = metadatas[index] if metadatas is not None else None
        if rid in found:
            prev_doc, prev_meta = found[rid]
            new_doc = normalize(documents[index]) if normalize else documents[index]
            out.append(carry_judged(prev_meta, prev_doc, new_meta, new_doc))
        else:
            out.append(dict(new_meta or {}))
    return out
