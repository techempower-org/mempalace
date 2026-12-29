"""Pre-mining defense against drawer_id collisions.

Runs immediately before a batched chromadb upsert. Computes the union of
incoming drawer_ids and existing drawer_ids that share a key with the
batch; raises ``CollisionError`` if any drawer_id appears more than once
in that union with conflicting ``(source_file, chunk_index)`` metadata.

Under the v2 hash recipe (see :mod:`mempalace.ids`) accidental collisions
are vanishingly rare — SHA-256 truncated to 24 hex chars makes random
collision ~2^-96. The scan exists for two reasons:

1. Catch upstream bugs that emit duplicate ``(source_file, chunk_index)``
   pairs in the same batch with conflicting content. ChromaDB would
   silently let the last-write win; the scan surfaces it as an
   actionable error naming both call sites.
2. Catch the astronomical-but-possible SHA-256 hash collision with a
   clear message instead of a silent overwrite at upsert time.

The scan does NOT fire on idempotent re-mines — when an incoming drawer
matches an existing one with the SAME ``(source_file, chunk_index)``
metadata, that is normal re-write behavior, not collision.
"""

from __future__ import annotations

from collections import defaultdict

from .ids import source_key


class CollisionError(Exception):
    """Raised by :func:`assert_no_collisions` when the pre-mining scan
    detects a drawer_id that would silently overwrite existing content
    or duplicate within a batch with conflicting metadata.

    The exception message names every colliding ``drawer_id`` and the
    full set of ``(source_file, chunk_index)`` pairs producing each one,
    so a user fixing one collision does not have to rediscover the next
    by re-running the mine.
    """


def _metadata_key(meta: dict) -> tuple:
    """Reduce a drawer metadata dict to the tuple used for collision
    discrimination. Two metadata dicts are 'the same chunk' iff their
    key tuples match. Falls back to ``(source_file,)`` when
    ``chunk_index`` is absent (diary entries, sentinels).

    source_file is compared in its stored form (row c06dd30a): the write boundary stores a path holding a
    PIN cue rewritten, so a re-mine's "PIN 1234 notes.md" and the row it stored before, "PIN [redacted
    code] notes.md", are the same chunk. The drawer id is a hash of the real path, so two files sharing a
    stored form still have different ids and never meet here (xreview r1 on #815)."""
    source_file = meta.get("source_file")
    if isinstance(source_file, str):
        from .redact import stored_identity

        source_file = stored_identity("source_file", source_file)
    chunk_index = meta.get("chunk_index")
    if chunk_index is None:
        return (source_file,)
    return (source_file, chunk_index)


def _same_chunk(new: dict, row: dict) -> bool:
    """Whether ``row``, stored under the id ``new`` has, is the same chunk of the same file although the two stored
    forms differ: the vault list changed since the row was written, so its path was redacted then and is not now.

    The row's ``source_key`` decides. A row written before that key existed is the same file when the path fits its
    stored form around the placeholders; its id, a hash of the real path, already matched."""
    path, stored = new.get("source_file"), row.get("source_file")
    if not (isinstance(path, str) and isinstance(stored, str)):
        return False
    if new.get("chunk_index") != row.get("chunk_index"):
        return False
    if row.get("source_key"):
        return row["source_key"] == source_key(path)
    from .redact import fits_stored_form

    return fits_stored_form(path, stored)


def assert_no_collisions(
    proposed: list[tuple[str, dict]],
    collection,
) -> None:
    """Abort the mine via ``CollisionError`` if any proposed drawer_id
    collides with itself or with an existing drawer in ``collection``.

    Args:
        proposed: list of ``(drawer_id, metadata)`` tuples for the
            chunks about to be upserted. ``metadata`` must carry at
            least ``source_file``; ``chunk_index`` is used when
            present.
        collection: a ChromaDB-shaped collection with ``get(ids=...)``
            returning a dict with ``ids`` and ``metadatas`` keys.

    Raises:
        CollisionError: when a drawer_id maps to two or more distinct
            ``(source_file, chunk_index)`` tuples in the union of
            incoming and existing rows.
    """
    if not proposed:
        return

    # Build incoming map: drawer_id -> set of metadata key tuples.
    # Using a set collapses duplicate-metadata cases (same chunk twice
    # in the batch) without flagging them as collisions.
    incoming: dict[str, set[tuple]] = defaultdict(set)
    metas: dict[str, dict] = {}
    for drawer_id, meta in proposed:
        incoming[drawer_id].add(_metadata_key(meta))
        metas[drawer_id] = meta

    # Query existing rows for any incoming id. ChromaDB's get(ids=...)
    # returns only the rows whose ids are present; missing ids are
    # silently absent from the result, which is what we want.
    incoming_ids = list(incoming.keys())
    result = collection.get(ids=incoming_ids, include=["metadatas"])
    existing_ids: list = result["ids"] if hasattr(result, "__getitem__") else []
    existing_metas: list = result["metadatas"] if existing_ids else []

    # Merge existing metadata into the incoming map. A real collision is
    # a drawer_id whose incoming + existing metadata key tuples are not
    # all the same. A collection may return rows nobody asked for: they have no
    # incoming metadata to be compared with.
    for drawer_id, meta in zip(existing_ids, existing_metas):
        new = metas.get(drawer_id)
        if new is None or not _same_chunk(new, meta or {}):
            incoming[drawer_id].add(_metadata_key(meta or {}))

    collisions = {did: keys for did, keys in incoming.items() if len(keys) > 1}
    if collisions:
        raise CollisionError(_format_collisions(collisions))


def _format_collisions(collisions: dict[str, set[tuple]]) -> str:
    """Render a CollisionError message that enumerates every colliding
    drawer_id and the metadata tuples producing it."""
    lines = [
        f"Pre-mining collision scan detected {len(collisions)} "
        f"colliding drawer_id{'s' if len(collisions) != 1 else ''}:",
    ]
    for drawer_id, keys in sorted(collisions.items()):
        lines.append(f"  {drawer_id}:")
        for key in sorted(keys, key=lambda k: tuple(str(part) for part in k)):
            if len(key) == 1:
                lines.append(f"    source_file={key[0]!r}")
            else:
                lines.append(f"    source_file={key[0]!r}, chunk_index={key[1]!r}")
    lines.append(
        "Each colliding drawer_id would cause the second ChromaDB upsert "
        "to silently overwrite the first. Fix the upstream chunker / "
        "miner to emit distinct keys, or investigate the SHA-256 hash "
        "collision."
    )
    return "\n".join(lines)
