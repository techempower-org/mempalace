# KG extraction through a gateway (opt-in)

`mempalace-kg-gateway` (`mempalace/kg_gateway_runner.py`) extracts knowledge-graph triples for new
drawers by calling an OpenAI-compatible gateway instead of a local model. It is **opt-in** and
**sends drawer text to that gateway**, which may serve a hosted model. The default path is still
the local worker (`mempalace-kg-extract`, [kg-extraction.md](kg-extraction.md)), and nothing here
changes that path.

## What it does

- **What it claims.** It takes rows from `mempalace_kg_extraction_queue` that were queued at or after
  `MEMPALACE_KG_GW_QUEUED_SINCE`, **newest first**. Rows queued earlier (an old backlog) are never
  claimed. Rows in skip wings are not claimed either. The write-through hook fills the queue when
  `MEMPALACE_KG_EXTRACTION_QUEUE=1`.
- **The call.** One chat call per drawer, using the write-through prompt with one change: the
  predicate rule is closed to the 39 canonical relations (`kg_canonical_vocab`). It uses the same
  6,000-character tail, parser and validator, and `max_tokens` 1024. It sends no temperature and
  no `response_format`, with thinking disabled. If the gateway rejects that field, set
  `MEMPALACE_KG_GW_DISABLE_THINKING=0`.
- **What it writes.** Triples go to AGE through the local worker's write path: `valid_from`
  from the drawer and `context = drawer:<id>`, plus a new edge property,
  `extractor = <model>/vocab-<sha8 of the prompt>`. Edges written by the local worker carry no
  `extractor`. The output follows [the extraction spec](specs/kg-triple-extraction.md)'s
  contract. It **refuses to start unless `PALACE_KG_CANONICAL_MAPPING=1`**, writes only the 39
  canonical relation names, and drops and counts a triple that maps to `other`
  (`dropped_noncanonical`).
- **Re-queued drawers.** A drawer is re-queued when it is re-mined. If its text is unchanged
  (the runner keeps a sha per drawer in the ledger), it is skipped: no call, no spend,
  `gw:skipped_unchanged`, and its earlier triple count is kept. Changed text is extracted again,
  and its edges are added to the old ones (spec open question 4).

## Guards (checked before every call, retries included)

| guard | effect |
|---|---|
| kill switch: `$STATE_DIR/STOP` exists (or `MEMPALACE_KG_GW_STOP_FILE`) | claimed rows released, exit 0; the unit will not start while it exists |
| `DEADLINE` passed | exit 0 |
| total spend + this call's worst case > `TOTAL_CAP_USD` | exit 0 |
| today's spend (in `DAY_TZ`) + worst case > `DAY_CAP_USD` | rows released, sleeps to the next day |
| more than `RATE_PER_MIN` call starts in the trailing 60 s (ceiling 50) | waits |
| in flight | at most `CONCURRENCY` calls (ceiling 2) |

**Spend** is metered at the configured gateway price, from each response's `usage`. Before each call
is sent, the ledger (`$STATE_DIR/ledger.sqlite3`) reserves that call's worst case: every prompt
byte counted as one input token, plus 1,024 output tokens. The call then settles to its real
cost. A timeout, a transport error, a 5xx or a missing `usage` keeps the reservation, because the
call may have been billed. A 429 or another 4xx settles at 0. Because of the reservation, the caps
hold with calls in flight and across restarts.

**Outcomes** (queue `error` column; all prefixed `gw:`):

- A **parse failure** is retried once. If it fails again, the row is marked done with
  `gw:parse_failed`, and nothing is written.
- **Excluded** rows are marked `gw:excluded:<reason>`, and nothing is sent. The reasons:
  - `skip_wing`: `SKIP_WINGS` and/or `SKIP_WINGS_FILE`, one of which is required (a named file that is missing fails closed);
  - `judged_secret`;
  - `private_path`: the source file is under `PRIVATE_PATH_PREFIXES`;
  - `secrets_strong_pass`: a secret pattern matches the text or the metadata;
  - `redact_changes_text`.
- A **single rejected request** (a 4xx other than auth or budget) gives `gw:rejected:http_<n>`.
  Three in a row stop the runner.
- **Missing or empty text** gives `gw:empty_or_missing`.
- **Unchanged text** on a re-queued drawer gives `gw:skipped_unchanged`.
- A **failed write** gives `gw:partial_write`. The count of triples written is kept.

**Exit status:** 0 deliberate stop · 1 repeated transient failures, secret patterns unavailable,
or a database error (the unit restarts after 5 min) · 2 bad config, including canonical mapping
off · 3 auth or budget refused by the gateway (it stays down).

## Key and privacy

- **The key file.** The key comes only from `MEMPALACE_KG_GW_KEY_FILE`: a regular file, owned by
  the user, mode 0600 or 0400. It is placed in the Authorization header and nowhere else. The CLI
  has no option that takes a key.
- **What is logged.** Logs carry drawer fingerprints (sha256 of the id, 12 hex characters), counts
  and money. Drawer text, triples and gateway error bodies are never logged; only the status and
  the error class are.
- **What is read.** `mempalace_private_drawers` is never read.

## Install (disabled until signed off)

```bash
install -m 0644 deploy/systemd/mempalace-kg-gateway.service ~/.config/systemd/user/
install -m 0600 deploy/systemd/kg-gateway.env.example ~/.config/mempalace/kg-gateway.env  # edit every CHANGE_ME
systemctl --user daemon-reload
mempalace-kg-gateway --check        # reads config + ledger; makes no call
```

Every limit is required (no defaults): price in/out, day cap, total cap, deadline, cutoff and the skip wings. The
unit runs with `Nice=15`, `IOSchedulingClass=idle`, `CPUQuota=50%` and `MemoryMax=1G`. The memory
limit leaves room for the embedding model the canonical mapper loads when
`PALACE_KG_CANONICAL_MAPPING=1`.

## Observe, stop, roll back

```bash
mempalace-kg-gateway --check     # one line: spend today/total, parse rate, pending, triples, last write, stop reason
mempalace-kg-gateway --status    # the same as JSON (calls and drawers by outcome)
touch ~/.local/state/mempalace/kg-gateway/STOP   # stop now; rm to allow a start
mempalace-kg-gateway --rollback-edges            # count this runner's edges (read-only)
mempalace-kg-gateway --rollback-edges --commit   # delete exactly those edges
```

`--check` exits 0 when everything is ok. It exits 1 (warn) when the parse rate is below 90 %, and
2 when the last stop was a failure.

The rollback deletes edges whose `extractor` equals the current tag, and nothing else. Entities
stay, because other edges may share them. Queue rows keep their marks.
