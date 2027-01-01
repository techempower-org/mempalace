# `mempalace.backfill_age`

Source: [`mempalace/backfill_age.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/backfill_age.py)

Backfill the AGE graph from an existing drawer table.

Phase 4 of the AGE-integration goal. Builds the full palace-graph + KG
state from drawer rows that were written BEFORE the write-through
middleware was registered. Companion to ``migrate_to_postgres``: that
script copies chroma → postgres, this one copies postgres-drawers →
postgres-AGE.

Design goals:

1. **Restartable.** A checkpoint table (`mempalace_kg_backfill_state`)
   tracks last completed (wing, room) pair. Re-running from scratch is
   safe but skips already-completed (wing, room) groups.
2. **Idempotent.** All inserts use MERGE, so the same drawer being
   processed twice has no duplicating effect.
3. **Bounded memory.** Streams drawer rows via server-side cursor
   (psycopg2's named cursor), processes one at a time, never holds
   the full result set.
4. **Configurable scope.** Can target one wing at a time, or all wings,
   or only do the high-level palace map (skip per-drawer entity
   extraction) for a fast first pass.

Three layers populated:

- Palace structure (Wing → Room → Drawer): from
  ``palace_graph_age.populate_from_postgres``. Idempotent re-MERGE.
- Entity extraction + MENTIONS edges: per-drawer regex extractor by
  default (configurable via env var).
- Optional: KG triples seeded from ENTITY_FACTS if present.

CLI entry point (registered as ``mempalace-backfill-age``):

    MEMPALACE_POSTGRES_DSN=... mempalace-backfill-age \
        --table mempalace_drawers \
        [--wing &lt;name>]  \
        [--skip-palace] \
        [--skip-entities] \
        [--restart]

The DSN comes from ``MEMPALACE_POSTGRES_DSN``. ``--dsn`` still works and wins
when given (even when empty), but a DSN in argv, password included, can be read
by any local user through ``/proc/&lt;pid>/cmdline`` and ``ps``, so callers should
use the environment.

What is guaranteed, for a caller that passes the DSN through the environment
alone: nothing here copies it into argv, and nothing ``main()`` itself prints
carries it. Some driver errors quote the connection string (psycopg quotes the
password of a URI with a malformed percent-escape), so when the backfill fails,
``main()`` prints one fixed line. It names the exception's class only when the
class is defined in builtins, psycopg or mempalace and really is that module's
attribute, with a plain identifier of at most 64 characters for a name; any
other class gets the label ``Exception``. A trusted psycopg error adds its
SQLSTATE when that is an exact built-in ``str`` (not a subclass) matching
``[0-9A-Z]&#123;5}``. If building the line fails at all, a literal fallback line is
printed instead, even when what failed was a ``KeyboardInterrupt`` or
``SystemExit`` raised while reading the error (fail closed). It never prints the
exception's message, arguments, chained causes or traceback, and nothing raised
afterwards carries the original exception as context. An ordinary caught failure
returns exit status 1; a ``KeyboardInterrupt`` from the backfill itself is not
turned into a status but raised again, as a new, empty one.

Logging: ``main()`` configures the root logger at INFO, and in the default
configuration psycopg's connection-failure records are DEBUG, so they are not
emitted. That is an observation about the defaults, not something this module
enforces.

Not covered: log records emitted by ``backfill()`` and the libraries it calls
(including this module's own warning when a batch commit fails), and Python
warnings. They go to the logging handlers and stderr unredacted; a caller that
needs them secret-free must not log at those levels. Also not covered: ``--dsn``
(the caller put the secret in argv), and another process of the same user
reading this one's environment.

## Functions

### `backfill`

```python
def backfill(*, dsn: str, table_name: str = 'mempalace_drawers', wing_filter: Optional[str] = None, skip_palace: bool = False, skip_entities: bool = False, extractor_name: str = 'regex', max_entities_per_drawer: int = 50, relation_type: str = 'mentions', confidence: float = 0.5, restart: bool = False, log_every: int = 500, commit_every: int = 100) -> dict
```

Backfill AGE graph from an existing drawer table.

Args:
    dsn: Postgres DSN — must point at a database where AGE is loaded.
    table_name: Source drawer table.
    wing_filter: If set, only process this wing: its drawers, and in the
        palace phase only its Wing/Room structure and the SHARED_VIA
        tunnels that include it (tunnels between other wings are an
        unfiltered run's).
    skip_palace: Skip Wing/Room/Drawer/SHARED_VIA population. Useful
        if you've already run it once and just want a fresh entity
        pass.
    skip_entities: Skip MENTIONS extraction. Useful for first-pass
        "just give me the palace map" on huge palaces.
    extractor_name: regex (default), spacy, llm — only regex
        implemented today.
    max_entities_per_drawer: Cap on entities per drawer write; same
        knob as ``kg_writethrough.make_age_writethrough``.
    relation_type: Edge label for drawer → entity mentions.
    confidence: Default confidence for extracted mentions.
    restart: Clear the checkpoint table before starting (forces a
        full re-backfill).
    log_every: How often to emit progress logs.
    commit_every: Flush pending KG writes + checkpoint marks every
        N drawers. Bigger batches amortize commit overhead but lose
        more progress on crash. Default 100 (~4× faster than per-
        drawer commit on the production palace per `techempower-org/mempalace#101`
        review). Set to 1 to restore the old per-drawer semantics.

Returns counters dict tracking what was processed.

### `main`

```python
def main(argv: Optional[list[str]] = None) -> int
```
