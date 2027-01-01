# KG extraction through a gateway (opt-in)

`mempalace-kg-gateway` (`mempalace/kg_gateway_runner.py`) extracts knowledge-graph triples for new
drawers by calling an OpenAI-compatible gateway instead of a local model. It is **opt-in** and
**sends drawer text to that gateway**, which may serve a hosted model. The default path is still
the local worker (`mempalace-kg-extract`, [kg-extraction.md](kg-extraction.md)), and nothing here
changes that path.

## What it does

- **What it claims.** It takes rows from `mempalace_kg_extraction_queue` that were queued at or after
  `MEMPALACE_KG_GW_QUEUED_SINCE`, **newest first**. Rows queued earlier (an old backlog) are never
  claimed. Rows in skip wings are not claimed either, nor rows another worker marked with its own
  error: the local worker's retry sets its error and moves `queued_at` to now, which would otherwise
  make a backlog row look new. A re-mine clears the error. Run one of the two workers on a queue, not
  both: the local worker completes rows by id alone, whatever the runner's claim. Several gateway
  runners may share a queue, each with its own `STATE_DIR`: a claim takes its rows with `FOR UPDATE
  SKIP LOCKED` under the runner's `worker_id`, and a row completes only for the worker that claimed
  it. Their limits do not add up on their own (see Guards). The write-through hook fills the queue when
  `MEMPALACE_KG_EXTRACTION_QUEUE=1`.
- **The call.** One chat call per drawer, using the write-through prompt with one change: the
  predicate rule is closed to the 39 canonical relations (`kg_canonical_vocab`). It uses the same
  6,000-character tail, parser and validator, and `max_tokens` 1024. It sends no temperature and
  no `response_format`, with thinking disabled. If the gateway rejects that field, set
  `MEMPALACE_KG_GW_DISABLE_THINKING=0`.
- **What it writes.** Triples go to AGE through the local worker's write path, with
  `context = drawer:<id>` and a `valid_from` that fits the graph's temporal contract
  (`YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SSZ`). That is the model's date when it gives a valid one,
  else the drawer's authored time normalised to that form. The runner also sets a new edge property,
  `extractor = <model>/vocab-<sha8 of the prompt>`. Edges written by the local worker carry no
  `extractor`. The output follows [the extraction spec](specs/kg-triple-extraction.md)'s
  contract. It **refuses to start unless `PALACE_KG_CANONICAL_MAPPING=1`**, writes only the 39
  canonical relation names, and drops and counts a triple that maps to `other`
  (`dropped_noncanonical`).
- **Re-queued drawers.** A drawer is re-queued when it is re-mined. If its text is unchanged
  (the runner keeps a sha per drawer in the ledger), it is skipped: no call, no spend,
  `gw:skipped_unchanged`, and its earlier triple count is kept. That holds only while the drawer still has
  the edges that text left (the ledger keeps a mark of them): once another runner, the local worker or a blank
  text has replaced or deleted them, it is extracted again. A record from before the mark was kept is not
  trusted, so its text is sent once more when it is next re-queued. Changed text is extracted again,
  and its edges **replace** the ones extracted from the earlier text, whichever worker wrote those: the
  delete, the new edges and the completion are one transaction. A reply that cannot be read
  (`gw:parse_failed`; an empty list inside prose is one: `Temporarily unavailable []`), an excluded drawer,
  one with a blank text included, and a failed write keep the earlier edges. If a re-mine re-queues a row
  while its call is out, the stale result is not written (`claim_lost`) and the new row is
  extracted on its own claim. The skip is scoped to the extractor tag, so a new model or prompt
  extracts again. The ledger's records belong to one database: point a runner at another database
  (a rebuild, or a switch) with a new `STATE_DIR`, or its skips would trust edges that database lacks.
  A drawer a rollback emptied comes back as `gw:rolled_back` and is never skipped,
  whatever a ledger remembers (see Rolling back).

## Guards (checked before every call, retries included)

| guard | effect |
|---|---|
| kill switch: `MEMPALACE_KG_GW_STOP_FILE`, else `$STATE_DIR/STOP`, exists | claimed rows released, exit 0; the unit will not start while it exists (`--may-start`) |
| `DEADLINE` passed | exit 0 |
| total spend + this call's worst case > `TOTAL_CAP_USD` | exit 0 |
| today's spend (in `DAY_TZ`) + worst case > `DAY_CAP_USD` | rows released, sleeps to the next day |
| more than `RATE_PER_MIN` call starts in the trailing 60 s (ceiling 50) | waits |
| in flight | at most `CONCURRENCY` calls (ceiling 2) |
| one runner per ledger | a lock beside the ledger; a second runner exits 2 |

The spend and rate guards count one ledger, and `CONCURRENCY` limits one process, so
`TOTAL_CAP_USD`, `DAY_CAP_USD`, `RATE_PER_MIN` and `CONCURRENCY` apply to each runner on its own.
A runner pointed at a new `STATE_DIR` starts with no recorded spend, so its caps apply again in
full. For a combined budget across runners, or across a new `STATE_DIR`, divide the caps between
the runners (less the spend already recorded), or enforce the total at the gateway key. Runners
sharing a queue also cost more than one would:

- a row held longer than the claim lease (900 s from the claim, waits included) can be claimed by
  another runner; both calls are paid, each
  in its own ledger, and only the new claimer writes (`claim_lost`);
- the unchanged-text skip is kept per ledger, so a re-queued drawer claimed by a different runner is
  extracted again, although its text is unchanged. So is one claimed by the same runner after its
  `STATE_DIR` was replaced. The new edges are then treated as those of a changed text (see Re-queued
  drawers). Where that adds them to the old ones, the graph holds the same fact twice, once per ledger.
  With the same model and prompt both carry the same `extractor` tag: nothing on an edge says which ledger
  wrote it, and a rollback of the tag deletes both. One runner per database, with one ledger, avoids it;
- the kill switch defaults to each runner's own `$STATE_DIR/STOP`: set one shared
  `MEMPALACE_KG_GW_STOP_FILE` for all of them, or stop each.

**Spend** is metered at the configured gateway price, from each response's `usage`. Before each call
is sent, the ledger (`$STATE_DIR/ledger.sqlite3`) reserves that call's worst case: every prompt
byte counted as one input token, plus 1,024 output tokens. The call then settles to its real
cost. A timeout, a transport error, a 5xx, or a `usage` without two non-negative integer token
counts keeps the reservation, because the call may have been billed. So does a `usage` that shows
billed tokens outside those two counts: a `total_tokens` other than their sum, `reasoning_tokens` over
`completion_tokens`, `cached_tokens` over `prompt_tokens`, any of these present but not a count (null
included), or any cache write (`cache_creation_input_tokens`, `prompt_tokens_details.cache_creation_tokens`),
which is billed above the input price. Palace requests carry no `cache_control`, so a live call shows none.

**Pacing counts sends.** The pacer reserves a slot at admission (counting every reservation), then the
drawer is checked again; right before the send, with no await in between, the kill switch, the deadline and
the pacer are checked once more, counting only calls already marked sent, and the call is marked sent at that
moment. A call whose slot was taken meanwhile is removed unsent and admitted again, so no `RATE_PER_MIN` + 1
calls are started by the runner in one 60 s window. That bounds when the runner starts a request, not when its
bytes reach the gateway: the HTTP client may still wait for a connection after the start. Prices and caps must be
finite and above 0. A 429 or another 4xx settles at 0. Because of the reservation, the caps
hold with calls in flight and across restarts, within the bounds below.

- **Bound: the settled cost is what `usage` reports.** A call settles to `prompt_tokens` and
  `completion_tokens` at the configured prices. Billed tokens shown in the fields named above
  (`total_tokens`, `reasoning_tokens`, `cached_tokens`, the cache-write counts) keep the reservation; any
  other field in `usage` is not read, and tokens a gateway bills and reports nowhere are not seen, so the
  gateway key's own budget stays the outer cap.
- **Bound: spend counts against the day the call is confirmed** (in `DAY_TZ`), right before it is
  sent. A call admitted before midnight and confirmed after it is admitted again against the new day's
  cap. A call confirmed just before midnight can still connect and be billed after it, so the spend a
  gateway bills on one calendar day can exceed `DAY_CAP_USD` by the calls in flight at midnight (at most
  `CONCURRENCY`, each at most its worst case). `TOTAL_CAP_USD` is not affected.
- **Bound: a call billed above its reservation stops the runner.** The caps hold only while each call
  costs at most its worst case. A reply whose `usage` prices above it (a gateway that adds its own
  prompt, or ignores `max_tokens`) is recorded at that cost (`over_reservation`), its triples are not
  written, and the runner exits 3 and stays down. The stop is one latch shared by the workers, set the
  moment any of them stops the run, and checked before every admission and again right before every
  send: from then on no call is admitted or sent, a parse retry included. The calls already sent when
  it is set finish and settle at what they report: at most `CONCURRENCY` calls in all, the one that
  stopped the run included. The latched stop decides the exit (3) and the recorded reason, even when
  another worker stopped for a cap or the deadline beside it, or a row's release failed (every
  gathered row's release is tried first), or the run was interrupted (Ctrl-C) after the stop; rows an
  interrupt leaves unreleased are claimed again when their lease lapses. The stop reason is recorded
  best effort: if the ledger cannot be written, the exit code still stands. A failing close of the
  HTTP client or the database pool does not change the exit code either. So the caps can be passed by what those calls cost above their
  reservations; the runner does not bound how far above, since the gateway sets the price. A gateway
  that bills more than it reports in `usage` is not seen; the key's own budget stays the outer cap.

**Outcomes** (queue `error` column; all prefixed `gw:`):

- A **parse failure** is retried once. If it fails again, the row is marked done with
  `gw:parse_failed`, and nothing is written.
- **Excluded** rows are marked `gw:excluded:<reason>`, and nothing is sent. The exclusions run when the
  row is fetched and again right before each send (after the pacer wait, and before the parse retry), on
  the row as it is then; a row that fails the second check releases its reservation. The reasons:
  - `skip_wing`: `SKIP_WINGS` and/or `SKIP_WINGS_FILE`, which together must name at least one wing (a named file that is missing fails closed);
  - `judged_secret`;
  - `private_path`: the source file is under `PRIVATE_PATH_PREFIXES`;
  - `secrets_strong_pass`: a secret pattern matches the text or the metadata;
  - `redact_changes_text`;
  - `changed_before_send`: the text changed between the fetch and the send.
- A **single rejected request** (a 4xx other than auth or budget) gives `gw:rejected:http_<n>`.
  Three in a row stop the runner.
- **Missing or empty text** gives `gw:empty_or_missing`.
- **Unchanged text** on a re-queued drawer gives `gw:skipped_unchanged`.
- **Each attempt is one transaction**: every edge it writes, then the queue row's completion,
  which applies only while the claim is still this runner's. Either all of it commits or none of it
  does, so an attempt's edges never commit without its completion, and nothing is ever taken back
  (a later re-mine can clear the completion while the edges stay).
- A **failed write** (a database error) rolls the attempt back and never completes the row. A
  transient error (the connection dropped) retries the whole transaction first, as the shared write
  helper does. Then the row is held with `gw:write_retry:<attempt>` until the claim lease (15 min)
  lets it be claimed again. The count rides on the queue row, so a re-queue (which clears `error`)
  starts it again. The third failed attempt completes it as `gw:write_failed` with no edges; it is
  not remembered, so a re-queue extracts again.
- A **commit whose outcome is unknown** (the commit itself raised) is read back. Completed: it
  landed, edges and all, and the text is remembered. Not completed: nothing landed; the row is
  released (`completion_failed`), to be extracted again. If the row cannot be read either, the runner
  claims nothing until it reads (so no second attempt at that drawer starts), then settles it the
  same way. A runner stopped first needs no record of it: unless a re-mine re-queued it meanwhile,
  the row is done with its edges or unfinished with none, and is extracted again once its claim lapses. If the read-back finds the row
  re-queued (a re-mine), the attempt is logged as superseded with its commit unknown, never as
  "nothing written": a re-mine can clear a completion that landed, so the newer row is no receipt for
  the attempt. Its edges, if any landed, stay beside those of the new extraction.
- `PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS` (shared with the local worker) must be at least 1, or the
  runner refuses to start (exit 2): below that the shared write helper returns without writing.
- A **value the literal check refuses** (it carries the AGE quote tag) is dropped before any write
  and counted in meta `dropped_invalid`; the rest of the drawer completes as usual.
- A **lost claim** (re-queued by a re-mine during the call or the writes) is counted as
  `claim_lost` in the ledger; the queue row is the new one and is extracted again. A claim lost
  during the writes rolls them back with the completion, as one lost during the call writes none.

**Exit status:** 0 deliberate stop · 1 repeated transient failures, secret patterns unavailable,
or a database error (the unit restarts after 5 min) · 2 bad config, including canonical mapping
off, another runner holding the ledger, or a rollback of the tag running · 3 auth or budget refused
by the gateway, or a call billed above its reservation (it stays down).

## Key and privacy

- **The key file.** The key comes only from `MEMPALACE_KG_GW_KEY_FILE`: a regular file, owned by
  the user, mode 0600 or 0400. It is placed in the Authorization header and nowhere else. The CLI
  has no option that takes a key.
- **Transport.** The endpoint must be HTTPS, or plain HTTP to a loopback host. Plain HTTP to any
  other host is refused unless `MEMPALACE_KG_GW_ALLOW_PLAINTEXT=1`, which is logged as a warning
  at every start. Set the override only for a LAN-only gateway, and record why in the env file,
  on the line above it.
- **What is logged.** Logs carry drawer fingerprints (sha256 of the id, 12 hex characters), counts
  and money. Drawer text, triples and gateway error bodies are never logged. Only the HTTP status
  and fixed local labels (`budget`, a transport exception class) are.
- **What is read.** `mempalace_private_drawers` is never read.

## Install (disabled until signed off)

```bash
mkdir -p ~/.config/systemd/user ~/.config/mempalace
install -m 0644 deploy/systemd/mempalace-kg-gateway.service ~/.config/systemd/user/
install -m 0600 deploy/systemd/kg-gateway.env.example ~/.config/mempalace/kg-gateway.env  # edit every CHANGE_ME
# The unit runs ~/.local/bin/mempalace-kg-gateway: link the console script from the environment
# mempalace is installed in (here a project venv; a pipx or uv tool install puts it there already).
mkdir -p ~/.local/bin
ln -sf "$PWD/.venv/bin/mempalace-kg-gateway" ~/.local/bin/mempalace-kg-gateway
~/.local/bin/mempalace-kg-gateway --help >/dev/null && echo linked
systemctl --user daemon-reload
```

The CLI reads its settings from the environment, as the unit does from its `EnvironmentFile`. To
run it by hand with the same settings, let systemd read the file with the unit's own parser:

```bash
kg() {
  systemd-run --user --quiet --pipe --wait --collect \
    -p EnvironmentFile="$HOME/.config/mempalace/kg-gateway.env" \
    "$HOME/.local/bin/mempalace-kg-gateway" "$@"
}
kg --check        # reads config + ledger; makes no call
```

Do not source the file in a shell instead: the shell reads it as code, not as `EnvironmentFile`
does. A line `MEMPALACE_KG_GW_MODEL=alpha;true` gives the unit `alpha;true`, but a shell sets
`alpha` and runs `true`; `$`, `#`, spaces, quotes and backslashes differ too.

The env file holds the database DSN, which may carry the database password: keep it 0600 and
owned by the runner's user, and never commit a filled copy. The gateway key is never in it (its own
file), so the subshell's environment carries the DSN and nothing else sensitive.

Every limit is required (no defaults): price in/out, day cap, total cap, deadline, cutoff and the skip wings. The
unit runs with `Nice=15`, `IOSchedulingClass=idle`, `CPUQuota=50%` and `MemoryMax=1G`. The memory
limit leaves room for the embedding model the canonical mapper loads when
`PALACE_KG_CANONICAL_MAPPING=1`.

**No filesystem sandbox.** It is a user unit, and the unit claims no sandbox beyond
`NoNewPrivileges` and `PrivateTmp`. A user unit's namespace options (`ProtectSystem`, `ProtectHome`,
`PrivateDevices`) need an unprivileged user namespace, which hosts that restrict them in AppArmor
(`kernel.apparmor_restrict_unprivileged_userns=1`, the Ubuntu default) refuse; `systemd-analyze
--user security` can still score such a unit well. A sandboxed form is a system template unit with
`User=`, which is not shipped here.

## Observe, stop, roll back

```bash
kg --check     # one line: spend today/total, parse rate, pending, triples, last write, stop reason
kg --status    # the same as JSON (calls and drawers by outcome)
touch ~/.local/state/mempalace/kg-gateway/STOP   # stop now (or your STOP_FILE / STATE_DIR/STOP); rm to allow a start
kg --rollback-edges            # count this runner's edges (read-only)
```

`--check` exits 0 when everything is ok. It exits 1 (warn) when the parse rate is below 90 %, and
2 when the last stop was a failure, or when the ledger says a run is in progress but no process
holds it (`stop died`).

**Rolling back.** The STOP file stops new calls, but a call already admitted can still write. Stop
the writer and make sure it has exited before deleting:

```bash
touch ~/.local/state/mempalace/kg-gateway/STOP
systemctl --user stop mempalace-kg-gateway     # returns once the process has exited
kg --rollback-edges --commit   # refused (exit 2) while any runner on the tag runs, anywhere
```

Roll back only while no runner of any tag runs on the queue: the re-queue clears the claim and the
completion of each drawer it emptied, whatever tag last extracted it, and only a runner on the same tag
refuses the rollback.

The rollback deletes edges whose `extractor` equals the current tag, and nothing else. Entities
stay, because other edges may share them. The delete is database-wide: every runner on the tag wrote
under it, on any host and with any `STATE_DIR`. So a committed rollback takes the tag's advisory lock
exclusive and is refused (exit 2) while anyone holds it shared, and a runner does not start while a
rollback holds it. A runner takes it shared when it starts, on a connection of its own, and holds it
while that connection lives: if only that connection is lost (a terminated backend), the lock goes
with it and a rollback can run beside the runner. The database fences that case, not the lock
connection: the runner reads the tag's rollback time when it starts, and each transaction that
completes a row with edges (an extraction) or on earlier edges (an unchanged-text skip) first takes the
tag's lock shared for that transaction and checks the time is still the one it read. A rollback
either committed before (the transaction is rolled back, nothing of it is written, and the runner
exits 3 and stays down: start it again, and it forgets its records under the tag) or cannot start
until the transaction ends. A skip also completes only a row not marked `gw:rolled_back`. In the same transaction
as the delete it re-queues each drawer whose edges it removed (`gw:rolled_back`, claim and completion
cleared; a drawer with no edge under the tag keeps its mark) and records its time for the tag in
`mempalace_kg_gateway_rollbacks` (created on first use, beside the queue table; each rollback's time is
later than the tag's last one, even if the database clock reads earlier, so the fence never mistakes a
new rollback for the one a runner read). A `gw:rolled_back` row
is never skipped as unchanged. A runner whose ledger the command never touched (another `STATE_DIR`)
reads that time when it starts and, once per rollback, forgets its records under the tag, so a later
re-mine of unchanged text is extracted again. The command also clears every unchanged-text record its
own ledger holds under the tag (parse failures included). The edge delete commits in the graph before
the ledger is cleared. The command marks the ledger (`rollback_pending`) before the delete and clears the mark after
the records; while the mark stands a runner refuses to start (exit 2, "an interrupted rollback"). If
the command stops between the two, run it again: it finds no edges left and clears the records. Both
the runner and the command read the mark while holding the ledger lock. A rollback for another tag is
refused while the mark names an unfinished one: finish that one first, with its model and prompt.
