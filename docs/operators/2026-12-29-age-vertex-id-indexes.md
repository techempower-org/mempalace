# AGE vertex-label `id` indexes, and AGE 1.8 for the KG write-through

**Date:** 2026-12-29
**Issue:** mempalace#607
**Scope:** `KnowledgeGraphAGE` setup (this repo) and the AGE version of the
`mempalace-db` image (deploy-side).

## Problem

With `MEMPALACE_KG_WRITETHROUGH=1`, every filed drawer writes its `MENTIONS`
edges through `KnowledgeGraphAGE.replace_mentions()`. For each edge it creates,
AGE checks that both endpoint vertices exist (`entity_exists()`):

- **AGE 1.6 and 1.7** scan the whole `Drawer` and `Entity` label tables for
  every edge. On a graph of about 1.5M drawers and 0.5M entities that cost
  about 130 ms an edge, and a 20-edge drawer took about 3 s. No index helps
  there: AGE 1.6 never uses one for this check.
- **AGE 1.8** (apache/age#2351, first released as `PG18/v1.8.0`) looks the
  endpoints up by index, but only when the label's table has a plain btree on
  its `id` column. AGE 1.8 creates `"<Label>_pkey"` for a label it creates
  itself. A label created on AGE 1.7 or older has no index on `id`, and that
  includes a graph carried to 1.8 by dump and restore. Postgres does not copy
  the parent `_ag_label_vertex_pkey` to the label's table. Without the index,
  1.8 still scans.

The issue's measurements, on the same graph:

| Setup | 20-edge write |
|---|---|
| PG16 + AGE 1.6.0 | about 2,960 ms |
| PG16 + AGE 1.6.0, `btree(id)` added | unchanged |
| PG18 + AGE 1.8.0, graph carried over, no `id` btree | about 1,204 ms |
| PG18 + AGE 1.8.0, `btree(id)` on `Drawer`, `Entity`, `Wing`, `Room` | 6–14 ms |

**The real fix is AGE 1.8** (`apache/age:release_PG18_1.8.0`) together with the
indexes. The indexes alone change nothing on AGE 1.6.

## What the setup does now

`KnowledgeGraphAGE` setup (`_ensure_vertex_id_indexes`) installs
`idx_<label>_id` (`USING btree (id)`) on the `Drawer`, `Entity`, `Wing` and
`Room` tables:

- It skips a label whose table does not exist yet. The next setup after that
  label's first vertex installs it, and so does the end of a `backfill_age`
  run.
- It adds nothing to a table that already has a valid plain btree on `id`, so
  AGE 1.8's own `"<Label>_pkey"` counts. An expression index such as
  `drawer_id_unique` (on `properties->>'id'`) does not.
- It never waits behind a writer for longer than the 2 s lock timeout. A busy
  table is skipped, logged at info, and the next setup retries. Each label
  commits on its own.

## Before deploying on a large graph

Once `CREATE INDEX` has its lock, it holds a SHARE lock on the table for the
whole build. That blocks writes to that label, and on a table of millions of
rows the build takes a while. Build the indexes ahead of the deploy, without
blocking writes, under the names the setup uses. The setup then finds them and
does nothing:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_drawer_id ON mempalace_kg."Drawer" USING btree (id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_id ON mempalace_kg."Entity" USING btree (id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_wing_id   ON mempalace_kg."Wing"   USING btree (id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_room_id   ON mempalace_kg."Room"   USING btree (id);
```

An interrupted `CONCURRENTLY` build leaves an invalid index under that name.
The setup does not count an invalid index, and it logs a warning naming it.
Drop the invalid index and build it again.

This is a production schema change. Running it is the operator's decision,
after a backup.

## Checking

This query lists the valid plain btrees on `id` for each label table:

```sql
SELECT c.relname AS label, ic.relname AS index
FROM pg_index i
JOIN pg_class c ON c.oid = i.indrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_class ic ON ic.oid = i.indexrelid
JOIN pg_am am ON am.oid = ic.relam
JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
WHERE n.nspname = 'mempalace_kg' AND am.amname = 'btree' AND i.indnatts = 1
  AND a.attname = 'id' AND i.indexprs IS NULL AND i.indpred IS NULL AND i.indisvalid
ORDER BY 1;
```

Tests: `tests/test_knowledge_graph_age.py` (the four `vertex` / `id btree`
tests; they need `TEST_POSTGRES_DSN` pointing at a throwaway Postgres with AGE).
