# Incremental hallways: O(changed drawers) per mine, with a full recompute as the check

Status: **design, for review before code.** Scope: the postgres drawer backend with `hallway_backend=postgres`. Chroma and the JSON hallway file keep the full recompute unchanged.

## The cost today

A mine of any size ends in `compute_hallways_for_wing` (`mempalace/hallways.py`), through three callers:

- `miner.py`, the derived-graph block;
- `convo_miner._compute_hallways_for_wing_safe`;
- `mempalace hallways --rebuild`.

Each call does four things:

1. It reads the `entities` and `room` of **every drawer in the wing**.
2. It builds the wing-wide spelling map (`_wing_file_keys`).
3. It counts every entity pair in every drawer.
4. It rewrites every hallway row of the wing (`replace_wing`).

The cost is O(wing) for any mine, even one that files a single drawer.

Measured on 12-16 (row f7546378), at 200k entity-seeded drawers:

| part | memory | time |
|---|---|---|
| the recompute | 775–986 MiB | 67–78 s |
| `replace_wing` of 242k rows, on a 523-chunk re-mine | | 54–63 s |

On the palace host (read-only, counts only), the largest wing had 218k drawers and 342k hallway rows. #848 removes the per-row primary-key lookup from the rewrite, but the work stays O(wing).

## The function to keep

The full recompute is a function **F(wing's drawers) → {pair: (count, rooms)}**. It has six rules:

1. A drawer counts when its `is_sentinel` is not set.
2. A drawer's spellings (`entities`, parsed) map through the **wing-wide** spelling map: a basename key's spellings cluster into files, and each file has a canonical spelling. An ambiguous spelling maps to nothing.
3. Each drawer adds 1 to every unordered pair of distinct canonical entities it holds, and adds its `room` to that pair's room set.
4. A pair is materialized when its count is at least `min_count`, which is 2 by default and configurable.
5. A materialized row keeps the accumulated dynamics of an existing row for the same sorted pair. Those are `strength`, `stability`, `last_activated` and `access_count`.
6. A wing with no drawers keeps its old rows (upstream #2684).

The incremental path must leave the hallway table exactly as F would for rules 1–5, on every pair's count and room set. Three things differ, on purpose:

- `created_at` is kept on rows that already exist. Today every recompute rewrites it.
- `label` is re-derived from the count and rooms, as today.
- Rule 6 does not apply. A wing whose drawers were all deleted ends with no hallways, which is what F gives a wing whose drawers exist but form no pairs.

## Three facts that shape the design

1. **Counts below `min_count` must be kept.** The hallway table stores only pairs at 2 or more. A new drawer that pairs A and B for the second time must find the first, so the incremental state is a **ledger of every pair's count**, including count 1. Its size is the wing's distinct pairs. The 12-16 note called this "M1, the count-1 tail". It was never measured on the palace host, and this lane is not cleared to measure it. See risk 1.
2. **The spelling map is wing-wide.** A new drawer can change how *other* drawers' spellings map:
   - `src/models/user.py` arriving makes a bare `user.py` ambiguous when `tests/models/user.py` is already there;
   - `app/src/main.zig` arriving makes it the canonical spelling over `src/main.zig`.

   Every pair counted under the old mapping of that basename key is then wrong. Adding the new drawer alone does not fix them. This is "M2, the spelling-change rate".
3. **Deletes come from many places**: changed-text re-mines, `delete_drawer`, purge, repair, wing split and dedup. An incremental update that hears only about adds drifts upward forever. Each path would have to remember to subtract, and a new path would silently forget.

## Design

### 1. Capture every change at the table: a statement trigger per event

A delta table records every change of a drawer that holds `entities`. The table is named `<drawer table>_hallway_delta`, with columns:

- `seq bigserial`
- `op` ('+' or '-')
- `wing`, `room`, `drawer_id`
- `entities text`
- `is_sentinel bool`

Three `AFTER ... FOR EACH STATEMENT` triggers fill it from the statement's transition tables:

| trigger | what it records |
|---|---|
| INSERT | `+` for each new row |
| UPDATE | `-` for each old row, then `+` for each new row |
| DELETE | `-` for each old row |

Checked on postgres 16, on a throwaway database:

- One trigger per event with `REFERENCING OLD/NEW TABLE` is accepted. One trigger for all three events is refused (`FeatureNotSupported`).
- An `INSERT ... ON CONFLICT DO UPDATE` fires the UPDATE trigger, recording `-` old and `+` new.
- An update that moves a drawer to another wing records `-` from the old wing and `+` into the new one.
- `wing` and `room` are columns on the drawer table (`metadata` has them popped), so the trigger reads them directly.

What the triggers do:

- **They catch every writer.** Every path that changes the drawer table, today's and tomorrow's, Python or SQL, records its delta in the same transaction as the write. A rolled-back write leaves no delta, and a committed write cannot lose its delta.
- **They don't parse.** The trigger copies the raw `entities` value. Parsing and mapping happen in Python, in the same functions F uses, so the two paths cannot drift on a parsing rule.
- **The cost is one `INSERT ... SELECT` per write statement**, with one row per changed drawer that holds `entities`. An UPDATE trigger that sees no change to `wing`, `room`, `entities` or `is_sentinel` records nothing. That is a `WHERE` on the join of old and new by id.

### 2. The ledger: three tables beside `mempalace_hallways`

| table | key | holds |
|---|---|---|
| `mempalace_hallway_pairs` | `(wing, entity_a, entity_b)` | `count int`, `rooms jsonb` as `{room: drawers}`, for **every** pair including count 1 |
| `mempalace_hallway_spellings` | `(wing, spelling)` | `base_key text` (indexed with `wing`), `drawers int`: how many counted drawers in the wing hold this spelling |
| `mempalace_hallway_ledger_wings` | `wing` | `seeded_at`, `min_count`, `drawer_table`, `last_verified_at`, `last_drift jsonb` |

- **Rooms are counted, not a set.** Subtracting a drawer removes its room from a pair only when no other drawer in that room still holds the pair.
- **`hallway_spellings` makes the map computable without reading the wing.** The wing-wide map for one basename key is `_spelling_clusters` over that key's spellings with `drawers > 0`, which is exactly the set `_wing_file_keys` builds.

### 3. Drain: apply the deltas for one wing

`refresh_hallways_for_wing(wing)` replaces the call to `compute_hallways_for_wing` at the three call sites. It runs in one transaction, under `pg_advisory_xact_lock` on the wing and the existing hallway lock:

1. Read the wing's delta rows, in `seq` order. Net them per drawer: a `+` and a later `-` of the same row state cancel out.
2. Collect the basename keys those rows touch. Read those keys' spellings from `hallway_spellings`. This is the **map before**.
3. Apply the spelling refcount changes, and compute the **map after** for the same keys.
4. **Check that the map is stable:** every spelling present both before and after maps to the same canonical entity, or to nothing in both.
   - **Stable:** subtract each `-` drawer's pairs under the map before, and add each `+` drawer's pairs under the map after. Upsert the changed `hallway_pairs` rows. Then, for each changed pair:
     - crossing up to `min_count` inserts a hallway row with new dynamics;
     - staying at or above it updates `co_occurrence_count`, `rooms` and `label` in place, keeping dynamics and `created_at`;
     - crossing down deletes the hallway row.

     F does the same: a pair below `min_count` loses its row and its dynamics.
   - **Not stable:** fall back to a full rebuild of the wing (section 4), and count the fallback.
5. Delete the drained delta rows, in the same transaction.

The drain reads the delta rows, plus the ledger rows of the pairs and keys they touch. It **reads no drawer row**. Its cost is proportional to the changed drawers times their entities squared, not to the wing.

### 4. Seed, rebuild and verify: the full recompute stays as the check

A full rebuild reads the wing through SQL on the drawer table, in the same **REPEATABLE READ** transaction that runs four steps:

1. Compute F with the existing functions, refactored out of `compute_hallways_for_wing` so that both paths call them.
2. Rewrite the wing's `hallway_pairs` and `hallway_spellings`, then its hallway rows as `replace_wing` does today, keeping dynamics.
3. Delete the wing's delta rows **visible in the snapshot**. A drawer write that commits after the snapshot keeps its delta, and the next drain applies it to the rebuilt ledger. Only the drain and the rebuild delete delta rows, and both hold the wing's advisory lock.
4. Stamp `hallway_ledger_wings`.

A full rebuild runs at these times:

- **Seed:** the first refresh of a wing with no `hallway_ledger_wings` row.
- **Configuration change:** `min_count` differs from the stamped value.
- **Fallback:** the spelling map is not stable (section 3, step 4).
- **Verify:** `mempalace hallways --verify [--wing W]` computes F, compares it with the ledger and the hallway table, and reports four counts: pairs missing, pairs extra, count mismatches and room mismatches. It stores them in `last_drift`, then rebuilds. A periodic run of that verb is the check the row asks for. Scheduling it, for example nightly per wing on the daemon timer, is the lead's to place. Drift that is not zero is a bug report, not a normal state.

### 5. Rollout

- **Opt-in:** `hallway_incremental` in config.json, or `MEMPALACE_HALLWAY_INCREMENTAL`. The default is off, as `hallway_backend` was. With it off, nothing changes: no trigger, no ledger, and the same full recompute.
- **Install:** `python -m mempalace.hallway_ledger install` creates the tables and triggers. It is idempotent and never drops anything. `uninstall` drops only the triggers, so drawer writes stop paying for them. The ledger tables stay until someone drops them deliberately.
- **Live step:** installing on the palace host, and turning the flag on, are deploy steps for the lead. Nothing here touches the live database.

## What is measured where

| question | where it is answered |
|---|---|
| A drain is exact | A property test on a throwaway postgres. Random sequences of add, delete, re-mine with changed entities, room change, wing move, sentinel, and `min_count` change run through the real backend collection. Spellings are drawn from a set built to change clusters: `main.zig` / `src/main.zig` / `app/src/main.zig`, `a/x.py` / `b/x.py`, `parser.c` / `parser.h` / `parser`, and `user.py` under two directories. After each drain, the hallway table and the ledger must equal F. |
| A drain is O(changed) | On a seeded wing of N drawers, k new drawers drain with **0 rows read from the drawer table**, from the `pg_stat_user_tables` deltas for that table, with a positive control. The statement count does not grow with N. Timing at N = 10k, 50k and 200k for k = 50, against today's full recompute. |
| Deletes subtract | Through the real paths: a changed-text re-mine of a file, `delete_drawer`, and a wing split. |
| The trigger cost on writes | Statements and wall time for a 523-chunk mine with the triggers and without. |
| M2, how often the fallback runs | The refresh returns `{"mode": "incremental" or "rebuild", "reason": …}`, and the mine logs it. The deployed code counts its own fallbacks, so the rate on a real mining day is a log grep, not a live probe by this lane. |
| M1, the ledger size | `count(*)` from `hallway_pairs` per wing after the seed, against the hallway row count. Run by whoever seeds. |

## Risks and limits

1. **The ledger is larger than the hallway table.** It holds every count-1 pair, and on the palace host that tail is unmeasured. A seed or fallback writes the whole ledger, which can cost more than today's write of count-2+ rows. Mitigation: the batched writes from #848, and seed one wing at a time. If the fallback rate turns out high, the next step is a scoped recount. A `hallway_drawers(wing, drawer_id, base_keys text[])` index (GIN on `base_keys`) would let a changed key recount only the drawers that hold it, not the wing.
2. **The post-mine block has other O(wing) costs.** `_compute_entity_tunnels_for_wing` still lists the wing's hallways. That is out of scope here, and the next row after this one.
3. **The drawer table gains three triggers.** Any tool that bulk-loads the drawer table (restore or migration) should disable them and run `--verify` after.
4. **The design is postgres-only.** Chroma palaces are local and small, and keep F.

## Delivery

One PR, in this order:

1. The design (this file).
2. Red tests: the property test, and the O(changed) test against a drain that does not exist yet.
3. The refactor of F into shared functions, with no behaviour change. The existing hallway suites hold it.
4. The ledger, the triggers, the drain, rebuild and verify.
5. The call sites behind the flag.
6. The measurements in the PR body.
