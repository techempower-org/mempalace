# Fork Changelog (techempower-org/mempalace)

Fork-ahead changes that aren't yet in upstream `MemPalace/mempalace`.
Upstream's release history lives in [`CHANGELOG.md`](CHANGELOG.md);
this file is the supplement.

> **This file is generated.** Add or edit a file in `docs/fork-changes/` and run
> `scripts/render-docs.py` to regenerate. Hand-edits will be
> overwritten on the next render.

Date-based sections, not semver — the fork tracks `upstream/develop` and
doesn't cut its own release tags. When a fork-ahead row lands upstream,
move the entry to the **Merged into upstream** section at the bottom
(kept ~30 days, then trimmed).

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

---


## [2027-01-01]


### Added


- **a timer reports when the rendered docs on main are behind, and can open the pull request** ([`fb4c700`](https://github.com/techempower-org/mempalace/commit/fb4c700))
  The rendered docs are refreshed on main after a merge. With Actions off
  that was done by hand, and nothing said when it was due.
  `scripts/render-drift-pr.sh` runs hourly from a systemd user timer on the
  host that runs the palace daemon: it fetches main, resolves the entries'
  commits, renders, and writes one CHECK line that says whether main has
  drifted. It needs no login. With `RENDER_DRIFT_MODE=pr` and a token file of
  its own it also runs `check-docs.sh` strictly and opens one
  `docs(generated)` pull request, or updates the open one; without that file
  it refuses, and it never uses the account's own `gh` login. It never
  merges. `scripts/install-render-drift-timer.sh` installs the reporting
  timer, and its `--dry-run` writes nothing. The render script's `--dry-run`
  works in its own clone, but pushes nothing, opens no pull request and
  writes no CHECK line.

  *Tests:* tests/test_render_drift_pr.py
  *Files:* `scripts/render-drift-pr.sh`, `scripts/render_drift_gh.py`, `scripts/install-render-drift-timer.sh`, `deploy/systemd/mempalace-render-drift.service`, `deploy/systemd/mempalace-render-drift.timer`


### Fixed


- **A fork-change resolver refusal stops the run instead of falling through to fork_pr** ([`7144ca1`](https://github.com/techempower-org/mempalace/commit/7144ca1))
  scripts/maintain-fork-changes.py resolves an entry's `commit: HEAD` from the
  commit that added its file, and refuses when the PR's merge sha disagrees
  ("refusing to choose") or when that sha is not on main. main() then handed
  every entry it had left unresolved to the fork_pr fallback, refusals
  included, so the API's sha was written anyway: past the cross-check in the
  first case, and in the second the branch commit itself, which the ancestry
  gate exists to stop. Only an entry that no commit added now goes on to
  fork_pr; a refusal stays unresolved and the run exits 1. One disagreement
  is no refusal: a PR merged with a merge commit, where file-add finds the
  branch commit and the API names the merge commit that brought it onto main
  (the merge holds it, its first parent does not). That merge commit is
  written, as the fallback wrote it before. Tests drive main() against a
  temporary repository with the API stubbed.


- **A listed value that a later rule cuts free of its token is redacted in the same call** ([`7c1073f`](https://github.com/techempower-org/mempalace/commit/7c1073f))
  The vault-hash pass looks up whole tokens, and it ran once, before the
  one-time-code and PIN rules. Both of those take a digit run even when
  letters follow it with no separator, so "code 482113<value>" was one
  token to the hash pass (a value under ten characters has no prefix
  entry to find it inside one), and "[redacted code]<value>" after the
  code rule: the listed value then stood alone and was stored raw. A
  second `redact()` took it, so the stored text was not a fixed point of
  the rules it was written under. `_redact_with` now runs the hash pass
  again in its settling rounds whenever a later rule changed the text
  since the hash pass last read it, its own hits included: it blanks
  placeholders before it reads a cue, so once a strong listed value is a
  placeholder, a cue before it reaches a context-only value after it,
  which only a second call took. It runs until it finds nothing new;
  text with no hit and no later change costs nothing more.
  `skip_vault_hash` still skips it.

  Tests: `tests/test_redact_vault_hash_fixed_point.py` (five code and PIN
  shapes at two lengths: the value is redacted, the result is a fixed
  point, a backend write's documents hold no value; a context-only entry
  under a credential-named metadata key is still taken on the second run,
  and left in prose with no cue; a `skip_vault_hash` control and an
  unlisted control) and a case in
  `tests/test_mine_redaction_postgres.py`: the convos mine as the
  daemon's child runs it stores the value in no table.
  `tests/test_redact_fixed_point_fuzz.py` feeds 8000 seeded synthetic
  inputs (listed values, cues, code and PIN words, digit and hex runs,
  separators) and asserts a second `redact()` changes none (79 changed
  before the first part of this fix, 0 after it; about 10 s).


## [2026-12-31]


### Fixed


- **file names are kept after an ordinary key; a secret key's value is taken whatever follows it** ([`6cf6d65`](https://github.com/techempower-org/mempalace/commit/6cf6d65))
  A run such as `LeaseRenewal2026_SignedCopy-v3` is kept in clear only as part
  of a file name or a path (#873). Two cases lost a real file name, and one
  kept a value it should have taken.

  - `--config=Name.pdf` lost its name: the pass for encoded keys looked at the
    run without the extension after it. It now judges the run in the whole
    text, by the same rule as the shape pass.
  - `artifact=Name/notes` lost its name: a key that names no file ended the
    question before the slash was looked at. The slash now counts.
  - A joined credential value followed by a file extension stayed readable
    when its key held the credential word glued to other letters. Such a value
    is now taken, whatever follows it.
  - Key detection ignores a quote, an encoded character or another pair before
    the value. The key is read whole, whatever its length, and decoded when it
    or its equals sign is encoded, in several layers too.
  - The value of a secret's key is followed to its end, however long, also in
    quotes and with blanks in it.
  - Whether a name may stay is judged on the text as it came in, before any
    other rule replaced a part of it.
  - A name that was taken before this change is kept only when the text names
    no secret, with a value or without one. What such a word refers to is not
    guessed, so `PGPASSWORD=x run --config=Name.pdf` is taken, as before.
    With `Name.pdf`, `config=Name.pdf` or `out=Name` there it keeps the name,
    also as before.
  - A placeholder that an earlier call wrote names no secret, so a second call
    changes nothing.
  - A version glued to a value (`.v2`, `.v1.2`) is no longer read as a file
    extension. `Name.v2.pdf` still is a file name.
  - With random text instead of a name before the `=`, or a second `=` in the
    run, the whole run is taken, as before; this now holds after a slash too.
  The cost: a file name after a key that only happens to hold such a word
  (`keyboard=LeaseRenewal2026_SignedCopy-v3.pdf`) is taken.

  *Tests:* new cases in test_redact_joined_cue.py
  *Files:* `mempalace/redact.py`, `tests/test_redact_joined_cue.py`


- **A wing-filtered AGE backfill builds only that wing's palace structure** ([`5f3a7f7`](https://github.com/techempower-org/mempalace/commit/5f3a7f7))
  `mempalace-backfill-age --wing <w>` (and palace-daemon's
  `/backfill-age` with a wing) scoped its entity phase to the wing, but
  its palace phase called `populate_from_postgres` with no wing. Every
  wing's Wing and Room nodes and Wing-CONTAINS-Room edges, and every
  SHARED_VIA tunnel (a Wing-to-Wing MATCH per wing pair), were MERGEd
  again. A 31-drawer probe wing ran 15+ minutes.
  `populate_from_postgres` takes `wing_filter`: it reads only that
  wing's rows and builds its Wing, its rooms and their CONTAINS edges
  (with drawers, its drawers). Of the tunnels it draws only those that
  include the wing: one query finds the other wings that hold its rooms,
  and each pair gets a tunnel unless it already has one (either way
  round); tunnels between other wings are left to an unfiltered run. The
  backfill hands its wing to the palace phase. An unfiltered run reads
  and builds as before, but it too draws a tunnel only for a pair that
  has none: it used to MERGE on the via room, and drew a twin beside a
  tunnel drawn through a different room. `shared_via_edges` counts the
  tunnels written, not the pairs tried.

  Tests: `tests/test_backfill_age_wing_scope.py` (DSN-free: a fake
  driver and a graph that records every statement) and
  `tests/test_backfill_age_wing_scope_live.py` (apache/age 1.6.0: a
  probe-filtered pass and backfill build only the probe wing; a new
  probe drawer in a shared room gets its two tunnels from a filtered run,
  once, and no second edge beside an existing one; a later unfiltered
  pass adds no twin where the room orders disagree; the unfiltered
  control builds three wings and three tunnels), which joins the test-postgres
  job.


- **mempalace mined --limit 0 lists every source on the daemon route, in pages** ([`f9052b0`](https://github.com/techempower-org/mempalace/commit/f9052b0))
  `mempalace mined --limit 0` is documented as "show all", but on the
  daemon route the CLI refused it, because the daemon refused 0 and one
  unpaged aggregation over a large palace passes its 10 s statement timeout
  (#620). palace-daemon#506 made `limit: 0` mean all and added keyset pages
  (`page_size`, `after`). The CLI now sends `limit: 0` with
  `page_size` 2000 and follows each page's `next_after` until it is None,
  then prints the merged listing (`--json`: the one-call shape, totals over
  every page, and `pages`), ordered as the local `--limit 0` orders it:
  wings by name, each wing's sources by drawer count, most first (the
  pages come in source_file order). A daemon older than #506 refuses `limit: 0`
  with -32602 before it runs anything; the CLI then says, as before, to use
  `--limit 1` or more, or `--palace`. A failure on a later page, or a
  cursor already followed (repeated at once or after a cycle), exits 2 with nothing on stdout, so a partial
  listing is never shown as the whole one. So does a reply that is not a
  page: empty, an error payload, one without the listing, or, once paging
  has started, one without a page block carrying `next_after`; only a valid
  first reply without a page block is read as a daemon that did not page.
  Each wing block is checked before the merge: an object whose `sources` is
  a list of objects, with integer totals and drawer counts. Any other shape
  exits 2 with the wing and page named, not with a traceback, and never as a
  listing that disagrees with its totals.
  A positive limit is sent as before, with no `page_size`.

  Tests: `tests/test_cli_mined_paging.py` (a fake daemon that pages as #506
  does: every call's arguments, the merged totals, the older daemon, a
  failure on page 2, a later -32602, a stuck cursor, a cycling cursor, an exact
  multiple of the page size, an answer without a page block, an empty,
  error or malformed reply on the first page and after it, each malformed
  wing block shape on either page, and the output
  order against the local route's, text and JSON).


## [2026-12-30]


### Changed


- **regression tests for late appends, failed checkpoint saves and shared-table aliases** ([`f28769a`](https://github.com/techempower-org/mempalace/commit/f28769a))
  Follow-ups from the #734, #803 and #805 reviews. Tests, and one docstring:
  - every pre-read mtime test now mines a second time: the tail is absent after the first
    mine, present after the second, and no passage is filed twice;
  - an append during a read that resumes from a checkpoint, and a final record cut short,
    are each mined by the next run;
  - an append that leaves the mtime unchanged is not seen until the file changes again.
    That bound is written in `_source_mtime_now` and pinned by a test;
  - the failed-save test makes the checkpoint store's write fail part-way, and shows the
    second read starts at 0 with no checkpoint left;
  - the embedding-stub check looks for conftest's own stub, not any lambda;
  - two palaces on one Postgres table set it up once and build one vector index, though
    the index-check counters are per object.

  *Tests:* test_convo_mtime_before_read.py, test_backends_postgres.py
  *Files:* `mempalace/convo_miner.py`, `tests/conftest.py`, `tests/test_convo_mtime_before_read.py`, `tests/test_backends_postgres.py`


### Fixed


- **the query sanitizer is linear on long runs of spaces and of quotes** ([`8792b8c`](https://github.com/techempower-org/mempalace/commit/8792b8c))
  The check for a query that ends in a question mark was a pattern with
  whitespace on both sides of an optional quote. On a long run of spaces
  after a question mark it was quadratic: 20,000 spaces took about 2 s
  with the GIL held. It now reads from the end of the text. The answers
  are the same: a test compares both on every short string. Removing the
  quotes around a query copied the text once per pair, which was quadratic
  on a long run of quotes. It now cuts the text once.

  *Tests:* tests/test_query_sanitizer.py
  *Files:* `mempalace/query_sanitizer.py`


- **diary_write reads a one-row entry back before it reports success** ([`4e92ebb`](https://github.com/techempower-org/mempalace/commit/4e92ebb))
  A long diary entry was read back after the write, a short one was not: a
  backend that acknowledged the write and stored nothing still ended in
  success and a "Diary entry" log line. The one-row path now checks that
  its row is there and otherwise returns success false. When the check
  itself fails (a timeout, a lost connection), or a Milvus level below
  Strong may not show the row yet, the entry may be stored: the
  result then carries error_class DiaryReadBackFailed and the entry id, so
  a caller can look before it writes the entry again. New postgres tests
  hold the rest of the rule: a statement timeout fails the write once, on
  the same connection, and a dead connection reconnects and stores it.

  *Tests:* tests/mcp/test_diary.py, tests/test_diary_store_or_raise_postgres.py
  *Files:* `mempalace/mcp_server/tools_diary.py`, `mempalace/backends/base.py`, `mempalace/backends/milvus.py`, `mempalace/backends/embedding_wrapper.py`


## [2026-12-29]


### Added


- **CI's postgres job runs the gateway runner's live tests, and a skip of them there is a failure** ([`a555863`](https://github.com/techempower-org/mempalace/commit/a555863))
  `tests/test_kg_gateway_runner_live.py` proves the runner's claims, its
  rollback fence and its tagged writes on a real AGE database, but CI never
  ran it. It is now the first file of the test-postgres job. It has to be
  first: the tests want a database with no palace tables and no graph, and
  skip on any other, and the job's other files create both. At the end of
  the list all five were skipped, the job was as green as before, and
  `mempalace/kg_gateway_runner.py` stayed at 0% there; first, all five run
  and that file reaches 58%.

  The job sets `MEMPALACE_REQUIRE_GATEWAY_LIVE=1`, which turns that skip
  into a failure, so a later reorder cannot switch the tests off unseen.
  The same holds when the step has no `TEST_POSTGRES_DSN`: required, the
  five tests fail instead of skipping. An empty `TEST_POSTGRES_DSN` counts
  as unset, so it never reaches libpq's defaults. Anywhere else they skip
  as before.

  `docs/kg-gateway-runner.md` says what two ledgers on one database do to
  the graph: a drawer claimed by the second is extracted again, and where
  its edges are added to the first one's, each fact is there twice under
  the same tag.


### Fixed


- **a failed re-mine on chroma no longer loses a drawer's triage verdict** ([`48cdbd9`](https://github.com/techempower-org/mempalace/commit/48cdbd9))
  On a backend that does not carry verdicts in place (chroma), the project
  miner re-filed a changed source by deleting all its drawers and holding
  their verdicts only in memory until the write put them back. A write
  that failed before the judged drawer's batch lost the verdict for good,
  and so did a retry after an earlier failure had restored it. The purge
  now keeps a judged drawer whose chunk comes back; it is deleted just
  before the batch that replaces it (so no key of the old row survives
  chroma's merging upsert) and put back from the snapshot if that batch
  fails. A judged drawer whose chunk is gone is deleted, as before.

  *Tests:* tests/test_rebuild_keeps_judged_drawers.py
  *Files:* `mempalace/miner.py`


## [2026-12-28]


### Added


- **A test pins that a diary entry's metadata gets the same redaction as its text on the postgres backend** ([`8cba5c5`](https://github.com/techempower-org/mempalace/commit/8cba5c5))
  tool_diary_write keeps an AAAK-shaped entry verbatim in the aaak_source
  metadata value, beside the expanded document. That value is the whole entry,
  so it must be redacted as the document is. The new
  tests/test_diary_metadata_redaction_postgres.py writes such an entry through
  tool_diary_write on a postgres collection, with a vault hash list holding a
  value built at run time, on the one-row path and on the chunked path, and
  reads every stored row back from the table itself: neither a document nor
  any metadata value holds the value, and the placeholder is in aaak_source.
  A control takes the value off the list and sees it stored, so the green
  comes from the vault-hash pass. Dropping the boundary's metadata redaction,
  the per-value redaction, or the hash pass each turns it red. It runs in
  CI's test-postgres job (added to its file list) and wherever
  TEST_POSTGRES_DSN names a throwaway database; it skips elsewhere.


- **`vault_hashes attribute` names the vault items whose values occur in a file of drawer rows** ([`f491cbb`](https://github.com/techempower-org/mempalace/commit/f491cbb))
  `python -m mempalace.vault_hashes attribute ROWS.jsonl` reads drawer rows,
  one JSON object per line, and prints one line per matching vault item: item
  id, item name, number of rows. It takes the same fields of each item as
  `build` and matches with the redactor's own hash pass, under the list's key.

  No value, hash, field name or row text is printed. A name is printed as
  `<name withheld>` when `redact()` would change it, or when it holds any
  vault secret of any length: as it is, percent-, HTML- or backslash-encoded,
  in other letter case, in compatibility characters, or split by spaces,
  accents or characters that do not show, in any mix of these. A value that is
  still on the list but no longer in the vault (replaced, deleted, retired) is
  known by its hash alone, so it is not recognised in other letter case.
  Percent-encoding is read as UTF-8, with no "+" for a space, and backslash
  escapes as `\uXXXX`, `\u{X}`, `\UXXXXXXXX`, `\xXX`, octal, or a backslash
  before a character. Base64 and
  look-alike letters of another script are not recognised. Nothing is written. Each kind of failure has its own exit
  code (2 the vault, 3 the file, 4 the list, key or prefix file, 5 anything
  else), and prints no item line, except that output failing part way (a
  closed pipe, exit 5) may be partly out. A rows file with a JSON key given
  twice is refused, and one that other users can open is said on stderr.

  Limits:

  - It matches what the hash pass matches. A value with a space, a quote or a
    comma in it, or one spelled another way (URL-encoded, base64), is not
    found.
  - It reads the vault as it is now: a value that was replaced is found only
    while the item's password history holds it.

  *Tests:* tests/test_vault_hashes_attribute.py
  *Files:* `mempalace/vault_hashes.py`, `mempalace/redact.py`


### Fixed


- **The postgres source manifest records no row for a path the write boundary rewrites** ([`734771d`](https://github.com/techempower-org/mempalace/commit/734771d))
  The convos miner's source manifest (`<table>_source_manifest`, postgres
  only) is a side table that takes no write through the redacting boundary,
  so it stored a session path exactly as given, where the same path in a
  drawer's metadata is stored in its rewritten form (a vault-listed value or
  a PIN cue in a directory name). `PostgresCollection.manifest_put` now
  records no row for a path the boundary rewrites, and clears one an earlier
  write left. Keying the row by the rewritten form instead would let two paths
  that rewrite alike share one row, so one could be taken as mined; with no
  row the next mine checks the file's drawers, as a mine without a manifest
  does on every backend.

  Tests: `tests/test_mine_redaction_postgres.py` runs `mempalace mine` as the
  palace daemon's child does (`--mode convos` on one session file and on its
  directory, `--mode projects`), with a vault hash list holding a value built
  at run time in the transcript text and on the source path, then reads every
  row of every table in a database of its own: none holds the value. A
  control with the value off the list sees it stored. A plain path keeps its
  manifest row; a second mine of the same session keeps every drawer as it
  was. The file joins the test-postgres job's list in ci.yml.


- **the conversation miner's paragraph chunker keeps breaks and indentation as written** ([`07574b4`](https://github.com/techempower-org/mempalace/commit/07574b4))
  A conversation with fewer than three `>` lines is chunked by paragraph.
  That chunker stripped each paragraph and rejoined short ones with one blank
  line, so longer breaks, indentation at a paragraph's start and trailing
  spaces were not stored as written (every word was). The line-group fallback
  for text without blank lines stripped its groups the same way.
  - A paragraph is now a span of the text less the blank lines at its edges,
    and a short one joins the drawer before it with the text that stood
    between them.
  - Text whose breaks are one blank line, without indentation or trailing
    spaces, is chunked byte for byte as before.
  - `CONVO_CHUNKER_VERSION` is not raised: that would mine every stored
    conversation again. A stored file keeps its drawers until it is next
    mined, and only the chunks that differ are filed again.
  - Drawer ids are positional, so a drawer moved to the private collection by
    hand kept its place only while the boundaries did. Its text is now followed:
    when it is no longer whole in the chunk of its own id, every chunk that
    holds part of it is filed privately. If the source was edited since, only
    its unchanged lines of 30 characters or more are followed. A redacted text
    whose value a boundary now splits is found by the text around the value.
  - The stored private text is what the next pass follows, so it is replaced
    last, after the chunks it moved to are filed, and a pass that read the
    file only up to a cut never replaces it with less.
  The strict xfail in `tests/test_verbatim_always.py` is gone, and its
  generated conversation property now compares paragraph breaks exactly.
  Not changed: the exchange chunker trims the spaces at both ends of a `>`
  line, and `normalize()` shortens four or more line breaks to three.

  *Tests:* 3 new cases in test_convo_miner_unit.py, 13 in test_sensitive_chunks.py; the xfail in test_verbatim_always.py is now a plain test
  *Files:* `mempalace/convo_miner.py`, `mempalace/sensitive.py`, `tests/test_convo_miner_unit.py`, `tests/test_sensitive_chunks.py`, `tests/test_verbatim_always.py`, `CLAUDE.md`


- **a statement or lock timeout raises to the caller; it no longer drops the connection and re-runs the statement** ([`52697e4`](https://github.com/techempower-org/mempalace/commit/52697e4))
  psycopg's QueryCanceled (a statement_timeout or a cancel, SQLSTATE 57014)
  and LockNotAvailable (a lock_timeout, 55P03) subclass OperationalError,
  the class a dead socket raises too. Both reconnect paths took them for a
  dead connection. The drawers backend dropped a healthy connection and
  ran the statement that had just timed out a second time on a fresh one.
  The AGE knowledge graph did the same to its cypher, so each KG statement
  timeout cost two. They are now told apart by SQLSTATE: a cancelled
  statement raises on the same connection (the KG rolls back first), and
  a dead socket still reconnects once.

  *Tests:* tests/test_postgres_reconnect.py, tests/test_kg_age_reconnect.py
  *Files:* `mempalace/backends/postgres.py`, `mempalace/knowledge_graph_age.py`


- **a drawer re-mined with changed text replaces its extracted KG edges instead of adding to them** ([`276ccd6`](https://github.com/techempower-org/mempalace/commit/276ccd6))
  Triple extraction MERGEs the two entities and CREATEs the edge, so each
  re-mine of a changed drawer added a further full set of RELATION edges and
  the facts of the old text stayed (open question 4 of
  docs/specs/kg-triple-extraction.md).
  - Both the local worker and the gateway runner now delete the edges
    extracted from the drawer's earlier text before they write the new ones.
    Only edges whose source and context are both "drawer:<id>" go, the pair the
    extractors write; an edge added by hand is never touched, and kg_add now
    refuses that pair.
  - Both delete inside the transaction that writes and completes, so a lost
    claim or a failed write leaves the old edges as they were. The local worker
    claims a row whose write failed again, and completes it with the error
    after the third time. It wrote the other edges and completed the row before.
  - The local worker does not start with PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS below
    1, which would send no write at all.
  - The gateway runner skips a text it has extracted only while the drawer still
    has the edges that text left. A ledger record from before this change does
    not say which those are, so its text is sent once more when it is next
    re-queued.
  - A model call that fails, or a reply that holds no whole JSON answer (one that
    is cut off, say), keeps the old edges. The local worker could not tell that from "no facts" before; it
    now completes such a row with an error text that says so, so the drawers
    left with their old text's edges can be listed.
  - An empty list counts as "no facts" only when it is the whole reply, all a
    code fence holds, or under "triples" or "facts" with no error beside it.
    One inside prose ("Temporarily unavailable []") keeps the old edges.
  - A drawer re-mined to a blank text loses its extracted edges, unless the
    gateway runner excludes the drawer: then it keeps them.
  - A drawer re-mined while the local worker's call was out is no longer
    completed with the old text's triples: nothing is written, and its queue
    row stays open for the new text.
  - An index on the edge's context (idx_relation_context), installed by either
    worker when it starts, with CREATE INDEX CONCURRENTLY, so edges are written
    while it is built. One start builds it at a time, and an invalid index left
    by a build that was cut off is dropped and built again. Without it the
    delete is still right, but reads the whole RELATION table.
  - Edges appended before this change stay until their drawer is next re-mined
    with changed text. An edge with no context at all is never matched and stays.

  *Tests:* 44 cases in test_kg_remine_replaces_edges.py on Postgres with AGE, each in a database of its own; run by CI's test-postgres job. The reply shapes are in test_kg_extractor.py
  *Files:* `.github/workflows/ci.yml`, `docs/kg-gateway-runner.md`, `docs/specs/kg-triple-extraction.md`, `mempalace/kg_gateway_runner.py`, `mempalace/kg_llm_extractor.py`, `mempalace/kg_triple_worker.py`, `mempalace/mcp_server/schemas.py`, `mempalace/mcp_server/tools_kg.py`, `tests/mcp/test_kg.py`, `tests/test_kg_extractor.py`, `tests/test_kg_gateway_runner.py`, `tests/test_kg_gateway_runner_live.py`, `tests/test_kg_remine_replaces_edges.py`, `tests/test_kg_triple_worker.py`, `website/reference/python-api/kg_gateway_runner.md`, `website/reference/python-api/kg_llm_extractor.md`, `website/reference/python-api/kg_triple_worker.md`


### Performance


- **replace_wing writes the changed pairs a batch at a time, new pairs with no primary-key lookup** ([`dd9f414`](https://github.com/techempower-org/mempalace/commit/dd9f414))
  A mine's hallway recompute ends in `PostgresHallwayStore.replace_wing`,
  which reads the wing's stored rows and writes only the pairs that changed
  (#726). Those writes went one `INSERT ... ON CONFLICT (id)` per pair: a new
  20,000-pair wing was 20,002 statements and 20,000 scans of
  `mempalace_hallways_pkey`. They now go `batch_size` rows to a statement
  (never past postgres's 65,535 parameters), and gone pairs are deleted in
  chunks of the same size. On the store's own connection the new pairs are
  plain multi-row INSERTs, with no lookup per row; a key already stored rolls
  the whole transaction back and it runs again with the same-wing upsert. On a
  caller's connection every write is that upsert from the start. An id another
  wing holds is still refused with ValueError (the upsert RETURNs its ids), and
  a kept or updated pair keeps its stored `created_at`.

  Measured on a throwaway postgres, 20,000 pairs: a new wing went from 20,002
  statements and 20,000 key scans to 12 statements and 0 scans (8.7-8.9 s to
  3.6-4.0 s); every pair changed went from 20,002 statements to 12 (10.3-12.1 s
  to 4.9-5.0 s; an update still finds its row, 20,000 scans either way); an
  unchanged rerun is 2 statements either way.

  Tests: `tests/test_hallway_replace_wing_batch_postgres.py` counts statements,
  parameters and key scans on a throwaway postgres (with a positive control for
  the scan counter) through `replace_wing` and `compute_hallways_for_wing`, and
  checks created_at, the last record of a repeated id, the refusal of another
  wing's id on both kinds of connection (the caller's earlier work survives),
  and a failure in a later batch leaving the wing as it was. The file joins the
  test-postgres job's list in ci.yml.


## [2026-12-27]


### Changed


- **the project miner opens each file relative to a verified root directory fd** ([`9d8b3c2`](https://github.com/techempower-org/mempalace/commit/9d8b3c2))
  `miner._read_text_no_follow` opens the mine root once as a directory, then
  each directory below it from its parent's fd with `O_NOFOLLOW |
  O_DIRECTORY`, then the file from the last one with `O_NOFOLLOW`, as
  before. Every name on the path must be a plain directory or file under
  the root when it is opened; otherwise the file is not read, as a file
  that is itself a link already was not.

  Nothing the scan finds changes: `scan_project` walks without following
  links and skips a file that is one. A root named through a link still
  reads its files, and a path given under the root as named or as resolved
  is found under either. Where `open` takes no `dir_fd` (Windows) the file
  is opened by its path, as before.

  Tests: `tests/test_read_relative_to_root_fd.py`. Two fakes of `os.open` in
  `tests/test_non_regular_file_guards.py` now also see the open by name
  relative to a directory fd, and let the directory opens through.

  The parallel prepare path relies on #839, which reads each file through
  this same reader; a mine case at one and two workers holds both paths to it.


### Fixed


- **the vault hash list is rebuilt within minutes of a vault edit, not on the next 3 h run** ([`1487fca`](https://github.com/techempower-org/mempalace/commit/1487fca))
  The vault hash list was rebuilt on a 3 h timer only, so a secret added or
  changed between two builds was stored raw until the next one (2026-12-16:
  7 tokens in 5 drawers). `python -m mempalace.vault_hashes refresh` syncs
  the vault CLI and compares each item's revisionDate, stored in the clear
  in the CLI's local copy, with the list's time. It builds when an item is
  newer, when the dates cannot be read, or when the list is over 3 h old.
  Otherwise it decrypts and writes nothing.

  A list's mtime is now the time its build began to fetch, so an edit made
  while a build runs counts as newer. Two drop-ins
  (`deploy/systemd/mempalace-vault-hashes.{service,timer}.d/zz-refresh.conf`)
  run `refresh` every 10 min. Existing installs change only once they are
  copied in.

  Limits:

  - `redact()` itself never asks the vault, so a write made between an edit
    and the next refresh (about 11 min plus the CLI calls) can still hold the
    new value raw.

  *Tests:* tests/test_vault_hashes_revision_refresh.py
  *Files:* `mempalace/vault_hashes.py`, `deploy/systemd/mempalace-vault-hashes.service`, `deploy/systemd/mempalace-vault-hashes.service.d/zz-refresh.conf`, `deploy/systemd/mempalace-vault-hashes.timer.d/zz-refresh.conf`


- **`mine --workers N` no longer loses text appended to a file while it is being mined** ([`183a250`](https://github.com/techempower-org/mempalace/commit/183a250))
  Flow 500f0d7a. The parallel mine read a file and took its mtime only after
  chunking it. Text appended in between was stored under the newer mtime
  without being read, so the next mine took the file as unchanged and never
  filed it. The mtime now comes from the open file itself, before the read, as
  the serial mine (#22) and the conversation miner (#734, #805) already do.

  Both halves use one reader now, so the parallel mine no longer follows a link
  put in a file's place after the scan, and it skips a named pipe or a file
  over the size cap as the serial mine does.

  *Tests:* tests/test_parallel_mine_read_mtime.py (10; 5 fail before the change, all with 2 workers; the serial cases are the control)
  *Files:* `mempalace/miner.py`, `tests/test_parallel_mine_read_mtime.py`


- **adding a drawer's first text again no longer undoes an encoding repair** ([`b166b95`](https://github.com/techempower-org/mempalace/commit/b166b95))
  `scripts/mempalace_repair_encoding.py --apply` rewrote damaged rows but
  left their `last_modified` alone. `add_drawer` reads that time to tell a
  changed row from an old copy of the text being added. When a split drawer
  had a chunk missing, or rows of two layouts, a repaired chunk whose text
  also stands elsewhere in the drawer passed for an old copy, and adding
  the first text again wrote the damaged text back over it.

  The repair now sets `last_modified` on every row it changes. The row's
  other metadata stays, and so do rows it does not change. The backup now
  holds each row's own `last_modified`, and `--restore-backup` puts it back
  with the text, so a restored drawer counts as unchanged again.

  Limits:

  - A program outside mempalace that changes a row and sets no
    `last_modified` is still told by its text alone, so in such a drawer its
    change can be written over.
  - Run `--apply` with writers paused, or run it again after: an add that
    read the rows before the repair writes its own layout over the repaired
    rows.
  - Rows repaired by an `--apply` before this change carry no such time, so
    adding the text again to a drawer with a missing chunk can still
    overwrite them. A backup from before it restores the text alone.

  *Tests:* tests/mcp/test_add_drawer_stale_tail.py, tests/test_encoding_repair.py
  *Files:* `mempalace/encoding_repair.py`


- **a metadata key that names a credential is told in any casing** ([`975c413`](https://github.com/techempower-org/mempalace/commit/975c413))
  Flow d183a707, a follow-up to #835. A metadata key that names a credential
  gets no hex exemption, but `author_id`, `tokenizer_sha256` and
  `secretary_id` only start like one and keep it. That was told apart in two
  fixed casings, so a key whose capitals end inside a word went wrong both
  ways: a 64-hex value under `AUTHORization_id` was stored as written, and a
  digest under `AUTHOr_id`, `TOKENIzer_sha256` or `SECRETAry_id` was redacted.

  The words are now read in any case. Only a capital after a lower-case letter
  starts a new word, so `secretArn_id` and `authOrigin_id` still name a
  credential. The words are also told by more of their letters: `secretarn_id`,
  `TOKENISSUED_HASH` and `AUTHORIGIN_ID` are no longer taken for "secretary",
  "tokenise" and "author", and their hex values are redacted. So are those
  under `AUTHOrIZATION_id`, `TOKENIsActive_id` and `SECRETAriaLabel_id`, and
  under any key with a new word inside the exempt one, such as `AUTHoR_id`.

  Limits: a compound whose second word has no capital of its own reads as the
  exempt word it starts like. `TOKENISACTIVE_ID` and `secretarialabel_id` keep
  a hex value, as before, and so now do odd casings such as `TOKENIsactive_id`.
  An exempt word cut by a capital, `tokenIZER_id` or `tokenizAtion_id`, is
  redacted.

  *Tests:* test_redact_credential_id_keys.py (52 test items red first)
  *Files:* `mempalace/redact.py`, `tests/test_redact_credential_id_keys.py`


- **adding the same text again in fewer rows no longer leaves the old layout's last rows behind** ([`543a52b`](https://github.com/techempower-org/mempalace/commit/543a52b))
  A drawer's id comes from its text, not from how the text was split. The
  same text added again after `chunk_size` grew, or after a new redaction
  rule shortened it, was written in fewer rows over the first old ones.
  The rest stayed: `get_drawer` returned the text with an old tail after
  it, a new rule's secret stayed readable in that tail, and the next
  replay answered `already_exists`.

  `add_drawer` now deletes those rows once the new ones have been read
  back, as `update_drawer` already did, and a replay is `already_exists`
  only when no row lies past the layout. A tail left by an earlier
  version goes the next time that text is added.

  A drawer that `update_drawer` changed keeps the id of its first text.
  Adding that text again used to overwrite part of an edit; it now leaves
  the drawer alone and answers `already_exists`, as it already did for a
  one-row drawer. An edit is told by the `last_modified` it sets, or by its
  text when a writer set none.

  A delete that failed left the old rows beside the drawer's one new row, and
  the next add answered `already_exists` when the first of them was gone or
  when the text was split at the size in force. That add now deletes them and
  keeps the one row, unless a row was edited since.

  The delete takes only rows that still carry the time the add read, so rows
  a second writer stored in between are kept on Postgres, Chroma and
  sqlite_exact. `delete(ids=, where=)` on sqlite_exact used to ignore `where`;
  now both must hold. On Postgres the graph hook is told only of the rows that
  delete took.

  Limits:

  - An update that lands between the add's first read and its write is
    overwritten: the write has no such condition.
  - pgvector, Qdrant and Milvus read the matching ids and then delete by id, so
    a row stored between those two calls is still deleted.
  - A new redaction rule that keeps the row count leaves the old unredacted
    rows in place, since the add still answers `already_exists`.
  - An old layout also stays when the drawer was changed since (new tags are
    enough), or when a secret redacted in it held a blank.

  *Tests:* tests/mcp/test_add_drawer_stale_tail.py, tests/test_backends_postgres.py, tests/test_sqlite_exact_backend.py
  *Files:* `mempalace/backends/postgres.py`, `mempalace/backends/sqlite_exact.py`, `mempalace/mcp_server/tools_write.py`


- **a hex credential under a metadata key like webhook_id or api_key_id is redacted** ([`fd2875f`](https://github.com/techempower-org/mempalace/commit/fd2875f))
  Flow 5a8f7157. A whole-hex metadata value under a key that ends like a
  digest or an id skips the hex shape, because a content hash is needed for
  dedup. `webhook_id` and `api_key_id` end that way too, so a 64-hex webhook
  id, a bearer credential, was stored as written.

  The exemption no longer applies to a key that names a credential (webhook,
  secret, token, password, passphrase, credential, bearer, api, private or
  access key, auth), at any depth. Inside such a key an id loses it at any
  depth too (`{"webhooks": {"living_room": {"id": ...}}}`); a digest loses it
  only directly inside, so `{"webhook": {"event": {"content_hash": ...}}}` is
  kept. `author_id`, `tokenizer_sha256` and `secretary_id` only start like a
  credential and keep it; `authOrigin_id`, `tokenIssued_hash` and
  `secretArn_id` do not.

  A digest under such a key (`secret_hash`, `token_sha256`) is redacted too:
  an unkeyed hash of a short secret can be guessed offline.

  Unchanged: a 40-hex value is read as a git sha under any key, a hex value
  under 32 characters has no shape, and generated ids under a top-level `id`,
  `ids` or `drawer_id` are kept. `pin_hash`, `session_key_id` and
  `hmac_key_id` are kept: those words are too broad to count as credentials.
  Rows already stored are not rewritten.

  *Tests:* test_redact_credential_id_keys.py (156 of 188 fail on main)
  *Files:* `mempalace/redact.py`, `tests/test_redact_credential_id_keys.py`


- **webhook ids inside JSON are redacted at any depth up to the caps; the text beside them is kept** ([`70e4c5f`](https://github.com/techempower-org/mempalace/commit/70e4c5f))
  The webhook text rules (#692) read a JSON value only as far as its first
  bracket, quote or escape, so an id in a list, an object or JSON stored in a
  string stayed. A line, or a whole document, that parses as JSON is now
  walked, and every key, string and number under a webhook key is replaced:

  - in JSON inside a string, up to 4 levels deep, also when the label is
    spelled with `\u` escapes that are themselves escaped;
  - beside a byte array, whose placeholder would break the JSON: the walk runs
    before the passes that write placeholders.

  Only the id itself is replaced; the text beside it stays byte-identical,
  whitespace and escapes too. An earlier form of this change wrote the whole
  line back with its escapes spelled out and then ran every pass a second
  time. That second round is gone.

  Not caught: a credential pattern, configured or built-in, does not match a
  secret that a JSON escape splits. `ghp_\u0041b1C2...` (a GitHub key) and,
  with `acme_[0-9]{8}` configured, `acme_\u00312345678` stay as written,
  beside a webhook id or not, as on main. The earlier form caught them beside
  a webhook id. Two rules still apply: a piece of the secret long enough for
  the token rule is redacted, and the PIN rule reads escaped letters.

  Text that is not valid JSON, is longer than 4,194,304 characters or nests
  past 64 levels goes through the text rules as before.

  *Tests:* test_redact.py (23 test items red first)
  *Files:* `mempalace/redact.py`, `tests/test_redact.py`, `website/reference/python-api/redact.md`


- **a token-shaped run of few distinct characters is redacted unless it reads as a mask; a 64-hex key needs only 3** ([`035f6f1`](https://github.com/techempower-org/mempalace/commit/035f6f1))
  A shape run with fewer than 8 distinct characters was always left as a
  mask, so a key a person types as a head and a repeated unit stayed in
  clear. It is now redacted from 5 distinct characters up, unless one
  character makes half of it. A short prefix (`ab-`) is judged by the
  text after it.

  At exactly 64 hex characters, a WPA/WPA2 raw key's form, only a run of
  1 or 2 distinct characters is left (`f` x 64, `ab` x 32): a repeated
  short unit is still a key a person may choose. Cost: a zero-heavy
  64-hex value, such as a padded address, is redacted too.

  *Tests:* test_redact.py (test_784_*, test_619_*)
  *Files:* `mempalace/redact.py`


## [2026-12-26]


### Fixed


- **vault hash list skips RETIRED-/REVOKED- items and a login's UUID password declared public** ([`dbc4d2d`](https://github.com/techempower-org/mempalace/commit/dbc4d2d))
  Two rulings of Sen (2026-12-26). (1) An item whose name starts with
  "RETIRED-" or "REVOKED-" (case-insensitive, after leading whitespace)
  holds a dead value, not a leak: it contributes no values, whatever field
  holds them. The prefix must start the name ("Retiredness notes" and
  "api RETIRED-x" list as before). (2) Flow e22be5bf: "palace-public" also
  covers a login password, but only on a login item (type 1) whose password,
  trimmed, is a whole 8-4-4-4-12 hex UUID listed in that item's plain text
  palace-public field (an id stored as a password). Every other login
  password stays listed, as do the same UUID in the password history or the
  TOTP, and a declaration made in a hidden field declares nothing.

  *Tests:* test_vault_hashes_retired.py (red first: 5 of 12) and test_vault_hashes_declared_uuid.py (red first: 4 of 22); 15 of 15 mutants red
  *Files:* `mempalace/vault_hashes.py`, `tests/test_vault_hashes_retired.py`, `tests/test_vault_hashes_declared_uuid.py`


- **The plugin hooks.json declares SessionEnd once; a test refuses any duplicate key** ([`a1e489c`](https://github.com/techempower-org/mempalace/commit/a1e489c))
  `.claude-plugin/hooks/hooks.json` declared the same `SessionEnd` block three
  times. JSON keeps only the last duplicate key, so two copies were dead text
  that an edit could make disagree with the one that loads. A test now parses
  the file with a duplicate-key check. (The backfill_age DSN half of this PR
  landed separately in #724.)

  *Tests:* 1 (tests/test_claude_plugin_hook_config.py)
  *Files:* `.claude-plugin/hooks/hooks.json`, `tests/test_claude_plugin_hook_config.py`


- **a listed vault value of 6-9 characters glued to a word by "-" is redacted** ([`a5d0136`](https://github.com/techempower-org/mempalace/commit/a5d0136))
  Flow da26f153 (c), row 04f8aa07. A city account number (8 digits) sat in
  135 drawer runs as "license-<value>". The hash pass cut "license-<value>"
  as one `[A-Za-z0-9_-]` token, and the prefix probe reaches only values of
  10+ characters, so the listed value never matched. The pass now cuts each
  write a fourth way, runs of letters, digits and `_` (`_HASH_ALNUM`), so a
  listed value of 6+ characters between "-" marks is looked up on its own.
  `_` still joins: an identifier holding a value (`<value>_suffix`,
  `acct_<value>`) is left, as before. The list builder keeps its three cuts
  (its note tokens are unchanged). Cost: one more regex pass per view; its
  tokens are mostly the third cut's and are looked up once per call.

  *Tests:* test_redact_vault_short_glued.py (red first at f1b25e78: 7 of 18); test_redact_vault_hashes.py's min-length equivalence covers the new cut
  *Files:* `mempalace/redact.py`, `tests/test_redact_vault_short_glued.py`, `tests/test_redact_vault_hashes.py`


## [2026-12-25]


### Fixed


- **search --budget-ms help says the budget is per hybrid request; its test stand-in is stricter** ([`384542c`](https://github.com/techempower-org/mempalace/commit/384542c))
  The `search --budget-ms` help now says the budget is per hybrid request, not a
  deadline for the whole command: `--mode auto` spends time on the fast route
  first and the deeper re-fetch gets its own budget (row ac64d158). The test's
  stand-in daemon records every request, GETs on any route included, so "exits 2
  before any request" means any, and closes its socket (row b11b2569). The repo
  root comes from the test file's own path and cli.__file__ must lie under it, so
  an installed mempalace can never stand in (row e388a509).

  *Tests:* test_cli_search_budget.py (help text; a stray GET is recorded; socket closed; an installed copy is refused)
  *Files:* `mempalace/cli/parser.py`, `tests/test_cli_search_budget.py`


- **escaped letters in a JSONL PIN word or account label are read; decoded escapes forge no placeholder** ([`683546e`](https://github.com/techempower-org/mempalace/commit/683546e))
  Split from #812 (Flow 2b8610af: the gap is on main). In a raw JSONL line the
  prose PIN pass (redact-pin-every-digit) reads only an escape of a decimal
  digit as its character; any other "\uXXXX" escape is held whole, so a PIN
  word or an account label with an escaped letter ("\u0050IN: 4821",
  "Account \u004Eo. 123456") was not found and its PIN and account stayed.
  The pass now reads each line twice and takes every span either reading
  takes. The first reading is #812's, unchanged. The second, only for a line
  holding a `\u` escape, reads every eligible Unicode escape (`\uXXXX` or a
  surrogate pair) as the character it spells (one that would change how the
  line reads, a quote, backslash, control character or lone surrogate, stays
  held; `\/` and the other JSON escapes are not decoded), so the label is found and its numbers are
  taken; it reads the line as the plain text it spells, a decoded letter
  costing a window what a letter does. So the pass takes everything #812's
  takes, by construction (xreview r1-r3 on #818 found decoded escapes that
  made an identifier, used up a window and hid a PIN word glued to a decoded
  letter; each is taken by the first reading). The second reading makes no
  held span from decoded escapes: a "[" is read as a plain character, at the
  same position, when the span from it through the first "]" after it holds
  a decoded character, so no placeholder whose brackets or letters came from
  escapes holds a PIN ("\u005bredacted code 4821\u005d", "[\u0072edacted
  code 4821]"), an outer "[" reaching the same "]" changes too
  ("\u005bredacted x \u005bredacted code 4821]", xreview r6 on #812), and a
  placeholder written as itself is still held, its digits kept; a token
  holding a decoded character is no identifier, nor is a drawer reference
  whose prefix holds one ("drawer_a_b\u005f4821abcdefab"). Bound: a PIN word
  found only by the second reading (an escaped letter in it) has the window
  plain text would give it, so decoded letters between it and its PIN count
  as letters. Every control character stays held as its escape (C0, DEL and
  C1, "\u0080" through "\u009f"), as in #812's view (xreview r4 on #818).
  The drawer prefixes and the tokens each walk the decoded positions with
  one cursor (xreview r4 on #818). Each reading costs what #812's pass
  costs, n log n at worst: the first reading's bracket scan runs two binary
  searches over the decoded positions per opening bracket that reaches a
  closing one, as #812's does (xreview r5 on #818); a line with an escape is
  read twice.

  *Tests:* test_redact.py (red first at
  *Files:* `mempalace/redact.py`, `tests/test_redact.py`


- **optional search legs raise a MemoryError, edit hits atomically and name a closet open or rerank scorer failure** ([`3560c61`](https://github.com/techempower-org/mempalace/commit/3560c61))
  Follow-ups from the #800-#802 reviews of the optional search legs:
  - `_run_search_leg` lets a `MemoryError` propagate from an optional leg (it is the
    process out of memory, not the leg failing); the catch policy is in its docstring.
    The enrichment's neighbor fetch lets it through too;
  - a reranker whose scorer fails (a GPU out of memory, a model that fails on first use)
    raises to the leg runner. `rerank()` used to log it and return the fused order
    itself, so the answer came back without `degraded`. A NaN or infinite score
    raises too: it made the order arbitrary and is not valid JSON;
  - closet enrichment runs on copies of the hits and commits only on success, so a
    leg that fails after editing some hits leaves every hit as it was;
  - only a not-found closets collection is a plain drawer-only search; an open that
    fails for another reason (a PermissionError) is named as a degraded
    `closet_boost` leg, and a `MemoryError` there propagates;
  - the reranker keeps a deep copy of the whole pool. Measured on real hits: 2.1 ms and
    273 KiB at 500 hits, 7.5 ms and 1.1 MiB at 2000, too little to share the tail with
    it; a rerank that edits the nested `also_in` and then raises proves
    why the copy must be deep;
  - the `degraded` key's union of values is written next to the leg table: `True`
    from this module (with `degraded_legs`), `"bm25-fast"` from palace-daemon's
    /search/hybrid budget fallback; a healthy search carries no `degraded` key at
    all, and the healthy tests now assert that (one
    shape across both repos stays open in palace-daemon).

  *Tests:* test_search_degraded_legs.py (a scorer that fails inside the real rerank; MemoryError from a leg and from the closet open; an enrichment that edits two hits then raises; a PermissionError on the closet open; no closets is not degraded; nested also_in; the healthy tests assert no key)
  *Files:* `mempalace/searcher/query.py`, `mempalace/searcher/candidates.py`, `mempalace/cross_encoder_rerank.py`, `tests/test_search_degraded_legs.py`, `tests/test_cross_encoder_rerank.py`


## [2026-12-24]


### Fixed


- **a PIN word takes every digit group on both sides of it, through the next paragraph** ([`4a64a51`](https://github.com/techempower-org/mempalace/commit/4a64a51))
  The prose PIN pass (redact-pin-prose) is changed to a single model, after
  two cross-model reviews kept finding the same secret in new layouts (an
  account number before a paragraph break, a PIN read out digit by digit
  before its label, one digit per table cell, line, backtick or bullet,
  space-padded cells). A PIN word now takes what lies on both sides of it:
  back to the start of its paragraph, and through its paragraph and the
  next. Each side reads at most 160 characters of content (whitespace,
  Unicode spaces and line or paragraph separators included, table punctuation, the characters a separator is
  made of, digits, placeholders up to a 63-character vault label, and JSON
  escapes in a raw JSONL line cost nothing, the same on both sides). Inside those windows every digit group is replaced, a single
  digit included, so no layout between the digits matters. An account
  number, a run of 5+ digits after an account, customer or client label
  ("Account number:", "(Customer No.)", "Client ID") or before "is your
  account number", is replaced only within 200 characters of content of a
  PIN word, counted as the windows count content (whitespace free); alone
  it is an order or bill number and stays. A "\uXXXX" escape of anything
  but a decimal digit is held whole: never replaced, never cut into, and one step between an
  account label and its number; an escaped backslash before it ("\\u4821")
  makes it a backslash and text, whose digits are taken (parity decides, in
  both walks and the account label). A PIN word or an account label starts a
  word right after a JSON escape ("\u201cPIN: 4821", "\u" and four hex
  digits), never right after a literal backslash's letters ("\\u201cPIN",
  "a\\nPIN"); after a hex digit ("\\u2014PIN") it does, which takes more. The
  reverse form ("4821 is your PIN") is also taken across a blank line, as the
  explicit matcher before this change took it. Sync never prunes a drawer
  whose stored source_file holds a redaction placeholder: the write boundary
  redacts that path, so its absence on disk proves nothing, and the drawer is
  kept and reported as unresolved. Digits are read as digits however they
  are written: a fullwidth or other decimal digit, and in a raw JSONL line a
  digit escape ("\u0034", "\uFF14"), which is replaced whole. In a JSONL
  line (one that starts with "{" and ends with "}"), a take outside every
  JSON string is a number: the whole number is replaced by a quoted
  placeholder, so the line still parses. A digit group inside an identifier
  (the hex hash of a drawer reference, `drawer_<wing>_<room>_<hex>`; or a hex
  token of 16+ characters whose digits and letters alternate as a hash's do,
  3+ groups of each: a commit sha, a content hash) is part of it and stays, so an AAAK closet line's drawer reference and a hash near a PIN
  word are not cut into pieces; a run that reaches into one is cut back to the
  part outside it. A drawer reference is protected from "drawer_" through its
  hash, so a digit in its wing or room ("drawer_diary_v2_<hash>", the diary
  ids) stays. Tokens are read with every escape the pass holds as a
  boundary, so its characters never join the token after it (an escaped
  digit is read as its digit and does: a PIN glued through one into a
  hash-like token is kept, the bound below), and a PIN glued into a
  token whose letters are not hex, or into hex text that is no hash
  ("4821abcdefab2"), is taken. Bound: a PIN glued into a 16+ character hex
  token that alternates as a hash does ("4821a1b2c3d4e5f6") is kept as an
  identifier. A PIN word or an account label inside a
  placeholder is part of it; a placeholder's 80-character label bound is
  counted as written, so a label of escaped digits the pass reads shorter is
  no placeholder when it is too long as written, as on main. The pass is its own fixed point: every check
  reads the same before and after a group becomes a placeholder. Bound in
  the safe direction: numbers in the paragraph after the PIN's go too
  ("Rent is 1500."), and a short number beside a PIN word ("solder PIN 13 to
  the header"); the paragraph after that, and a single digit outside every
  window, stay. Near-linear: the forward windows are one walk and each
  backward window stops at the previous PIN word; locating held spans and
  identifiers adds O(n log n) bisects, and an account pairs through one
  walk per PIN word, kept for every account after it, so a run of free
  characters is walked once, not once per account (CI on e36a517c: 4000
  accounts after 100,000 spaces took 58 s); in a JSONL line each number is
  widened once, however many takes it holds (xreview r3 on #812).

  *Tests:* test_redact.py (every finding of
  *Files:* `mempalace/redact.py`, `mempalace/sync.py`, `tests/test_redact.py`, `tests/test_sync.py`


- **each drawer keeps the sha256 of its source path; mining reaches only that file's rows** ([`a5b2c0e`](https://github.com/techempower-org/mempalace/commit/a5b2c0e))
  The write boundary redacts metadata, source_file included, so a path whose
  name holds a PIN cue ("PIN 1234 notes.md") is stored rewritten. Every
  operation that then selected by the path as the miner knows it missed those
  rows: a failed mine left its first batches searchable, file_already_mined
  never saw the file as mined (it was mined again every run), a re-mine kept
  a shrunk file's obsolete tail, and the collision guard refused a re-mine of
  the file (row c06dd30a; CodeRabbit on #812). Two paths can share one stored
  form ("PIN 1234 notes.md" and "PIN 5678 notes.md"), so a stored form is no
  identity (xreview r1-r2 on #815). One model (Sen 02:41): the write boundary
  stores source_key = sha256 of the path as the miner knew it on every
  drawer with a source_file (mempalace.ids.source_key), before redaction, and
  redaction keeps a 64-hex source_key verbatim. A row's key comes from an
  enclosing write that sent the row down as it arrives, same key and stored
  path, when that write is on the same store (a backend's add calling its own
  upsert) or on the collection wrapping it (EmbeddingCollection names its
  backend as its write delegate; its write calling the backend's sees the
  path already redacted); a write to any other store inherits nothing. The
  store's key comes first: an upsert or update reads it for every row naming
  a source_file whose owner no enclosing write has read, whatever path the
  write gives it (a row's id comes from its file's path; an update, upsert or
  rename_wing of rows read back carries their redacted path). An add reads
  none, since no backend's add replaces a held row by itself (Chroma ignores
  the id, postgres does nothing on conflict, sqlite_exact refuses it;
  pgvector's and qdrant's add call their own upsert, which reads). Then the
  enclosing write's key, then the row's own source_file. A row naming no
  source_file gets no key: an update merges into the stored row and keeps
  its key; an upsert on a replacing backend drops the path and the key
  together, as main drops the path. The key a caller puts in its metadata is
  always dropped, and a write whose metadatas do not line up with its ids
  fails (xreview r3-r5 on #815).
  The rebuild purge and the failed-mine cleanup of the sequential mine delete
  where source_key is the file's key, then the rows under the literal path
  with no key, by id, as main deletes them, every read first, so a failed
  read deletes nothing; the postgres rebuild deletes the source's ids the
  fresh chunks do not reuse, found the same two ways. The parallel mine path
  has no failed-mine cleanup, on main as here (row 4edd1f72).
  file_already_mined reads by literal source_key, then the literal path for
  rows with no key; the project miner's prefetch shortcut reads by the stored
  path and counts a row only when its key is the path's, or it has none,
  so a file stored under a redacted form falls back to file_already_mined.
  A row with no key under a path holding a redaction placeholder was written
  before keys, and any file whose path redacts to it could own it, a file
  literally named so included, and a legacy row read back and written again
  under that path gets no key from it: no purge deletes it and no mined check counts
  it; it is counted and logged by key prefix, never deleted by guess (xreview
  r5 on #815). A keyless row under a plain path goes with that path, as main. The failed-mine
  compensation first deletes the ids that run created (those absent before
  their batch). The collision guard compares source_file in its stored form
  (the drawer id is a hash of the real path, so two files never meet there).
  Postgres indexes source_key. The stored-key read before a write finds nothing in a
  collection not created yet (a new palace's first write on qdrant or pgvector). A
  source adapter's unchanged-item check compares against the boundary's form, key
  included, so an unchanged item is still not re-embedded. The 12 quarantined drawers
  re-mine from #812's output.

  *Tests:* test_redacted_source_path.py (36 tests — the stored path differs; every drawer stores the key of its path, the write boundary keys from the path it is given and a nested write keeps it, redaction keeps a source_key and only that; a failed mine removes the drawers it wrote, keeps a row stored before its batch, deletes by id when the path delete fails; a mined file is seen as mined by its own key; neither a read, a delete nor a rebuild by one path reaches another with the same stored form, nor a file named as another's stored form; a shrunk file, also in a redacted wing, loses its tail; an update, upsert, rename_wing or forged key keeps a row's owner; an unrelated write inside an outer write, the same id written to another store, or another store sent the enclosing write's very key and stored path, is keyed from its own path or keeps its own owner, while a write calling its own upsert passes the key down; an add over a held row (an add calling its own upsert) and an update naming no source keep the row's owner; metadatas that do not line up with ids fail the write; legacy keyless rows under a placeholder path survive a file named as that path and do not make it mined, also after an update or upsert of their read-back metadata; a partial update through a merging self upsert keeps the key; a later write with another plain path keeps a stored row's owner; the prefetch shortcut counts no other file's rows; a failed purge read deletes nothing; a failed re-mine leaves no mixed rows; a row without chunk_index goes with its source; legacy keyless rows under a redacted form are counted, never deleted; keyless rows under the literal path go on a re-mine as main; postgres indexes the key). test_miner.py, test_miner_single_file.py, test_mine_file_errors.py — the fakes that keyed a failing purge on a source_file delete key on the file's source_key. test_wing_split_metadata_merge.py, test_embeddinggemma2_repair.py expect the key on rows naming a source_file.
  *Files:* `mempalace/backends/base.py`, `mempalace/backends/embedding_wrapper.py`, `mempalace/backends/judged.py`, `mempalace/backends/postgres.py`, `mempalace/collision_scan.py`, `mempalace/ids.py`, `mempalace/miner.py`, `mempalace/palace/mined.py`, `mempalace/redact.py`, `mempalace/sources/context.py`, `tests/test_embeddinggemma2_repair.py`, `tests/test_mine_file_errors.py`, `tests/test_miner.py`, `tests/test_miner_single_file.py`, `tests/test_redacted_source_path.py`, `tests/test_wing_split_metadata_merge.py`


- **a PIN written in prose, and an account number beside it, are redacted** ([`cf0a6fb`](https://github.com/techempower-org/mempalace/commit/cf0a6fb))
  A renewal notice read in a session printed a city account number and its PIN
  as sentences. The PIN-name rule takes only an assignment ("PIN: 4821",
  "pin=4821"), so both passed through (row f295c831). A new late pass,
  _redact_pin_prose, takes:
  - every 4+ digit run in the window after "PIN" or "Pin" (also "PIN No."/"PIN #"),
    "PIN number"/"PIN code" or "passcode" (any case): the rest of the word's
    paragraph, to a blank line (real or escaped) or 160 characters of content,
    with whitespace, table punctuation, runs of 4+ digits and placeholders already
    written free ("Your PIN for account 123456 is 4821", a table's
    "| Account number | PIN |\n| --- | --- |\n| 123456 | 4821 |" with
    separators of any width). A window that has taken no run since its word
    crosses one paragraph break ("Your PIN is shown below.", a blank line,
    "**4821**"). A run is 4+ digits with single spaces or hyphens, or 4+ single
    digits read out with commas ("4, 8, 2, 1"; "1,500" is no run). A
    placeholder hides nothing after it and counts as a run taken, so a second
    pass sees the same window; each window spends its budget from its own PIN
    word;
  - a run before "is your PIN" (also across a real or escaped line break);
  - an account number ("account", "acct", with number/no./#/id) of 5+ digits
    within 24 characters (a period only after No, Nr, Num or Acct: "(Customer
    No.)"), or before "is your account number", only when a PIN
    word is within 200 characters either side (a bisect over the sorted PIN
    words); alone it is an order or bill number and stays.
  Only the digits are replaced, with "[redacted code]" and no hash. A lower-case
  "pin" alone is left (a header pin). Bound in the safe direction: any 4+ digit
  run in a PIN word's paragraph after it is replaced, electronics notes,
  years and amounts included ("Connect PIN 1000 to ground", "Your PIN was
  changed in 2024. Your rent is 1500 per month."). No quadratic scan: the
  windows are one left-to-right walk and each reverse form starts only at a
  digit run's first digit.

  *Tests:* test_redact.py (PIN in prose in eight forms incl. a raw JSONL line; an account number beside a PIN in four forms; six leave-alone cases; an account number 200+ characters from a PIN word stays; xreview r1's bypasses — title-case Pin, real line breaks, a markdown table, a 33-character gap, a quoted JSONL value; xreview r2's — PIN No., wrapped reverse forms, an account number before its label; xreview r3's — an account-qualified PIN, a two-column table, a PIN after a placeholder; xreview r4's — a 53-character gap, 20-dash and 100-dash table separators, a padded table, a blank line ends the window; xreview r5's — a PIN below its notice after one or two blank lines (also escaped, also after an earlier PIN in the paragraph), Customer No. and Acct. No. labels, comma-spoken digits; an empty window crosses one break, not two; thousands separators are no run; dense PIN words do not stretch the window; six adversarial inputs under 10 s)
  *Files:* `mempalace/redact.py`, `tests/test_redact.py`


## [2026-12-22]


### Fixed


- **Every search path sanitizes the query and says what it changed** ([`c1b09fb`](https://github.com/techempower-org/mempalace/commit/c1b09fb))
  Only the MCP `mempalace_search` tool ran `sanitize_query`. CLI
  `mempalace search` (daemon and local routes), the Hermes search tool,
  Hermes prefetch and Layer 3 (`MemoryStack.search`, `Layer3.search`,
  `Layer3.search_raw`) searched the raw text, so a system prompt pasted
  ahead of the question was searched as a whole. They now search the
  cleaned query.

  A changed query is reported: on stderr by the CLI and by `search_raw`,
  in the text by Layer 3 `search` and Hermes prefetch, and as
  `query_sanitized` plus `sanitizer` by the MCP and Hermes tools, errors
  included. The report adds `truncated` (part of the query's content was
  dropped) and `replaced_lone_surrogates`. Edge whitespace is trimmed
  from every query and is not reported. When the daemon's own pass
  changes the CLI's cleaned query again, the CLI names the query the
  daemon searched on stderr.

  A cleaned query can now be short enough to forward to a local hub, so
  a CLI search that asks for JSON output, filters by `--tag` or sets
  `--limit` apart from `--results` stays on the direct path: the hub
  hand-off renders text only, sends no tags and sizes the result by
  `--results`.

  Ports the sanitizer parts of upstream 8dd706ab and 96169415.

  *Tests:* test_layers_sanitized_search.py; new cases in test_query_sanitizer.py, test_cli.py, test_hermes_integration.py, test_hub_forward.py and mcp/test_search.py
  *Files:* `mempalace/query_sanitizer.py`, `mempalace/cli/cmd_query.py`, `mempalace/cli/_hub.py`, `mempalace/integrations/hermes/__init__.py`, `mempalace/layers.py`, `mempalace/mcp_server/tools_read.py`


- **sync refuses a missing or database-less palace with exit 2, like purge, prune and mined** ([`7b8d0c0`](https://github.com/techempower-org/mempalace/commit/7b8d0c0))
  `sync` was left out when `purge`, `prune` and `mined` were moved onto one
  open-and-refuse sequence (#485). Its local route printed the refusal and
  returned, so every way of not reaching the palace exited 0, and a sync
  that raised exited 1, which the contract keeps for "ran and selected
  nothing":

      condition                 sync before    after
      missing palace dir            0            2
      dir with no database          0            2
      backend unresolvable          0            2
      sync raised                   1            2

  The shared helper is split in two: `_palace_or_refuse` resolves the
  backend and gates the local precheck, and `_open_drawers_or_refuse` runs
  it and then opens the drawers. `sync` runs only the first half, on its
  local route, before the header is printed: `sync_palace()` opens the
  drawers itself under the palace lock, so opening them here too would be a
  second connection for nothing. The daemon and job-queue routes are
  unchanged; they never opened the palace in this process. The apply-scope
  rule still runs before the preview, and the confirmation path is untouched.

  Two behaviours the helper gains from sync, for all four commands: a
  resolution error other than a backend mismatch or an unknown name is a
  refusal (exit 2) rather than a traceback, and a directory that exists
  without a database is named as that ("exists but has no ... yet. Run:
  mempalace mine <dir>") instead of "No palace found", the words the
  palace state renderer and sync already used.

  *Tests:* exit-code table grows a sync column (6 cells red on the previous code) and a row for any other resolution error (4 cells); 4 superseded sync assertions now expect exit 2
  *Files:* `mempalace/cli/cmd_query.py`, `mempalace/cli/cmd_sync.py`, `tests/test_cli_palace_exit_codes.py`, `tests/test_cli_purge_sync_backend.py`, `tests/test_cli.py`


## [2026-12-21]


### Fixed


- **mine --dry-run on a convo .jsonl no longer creates, locks or prunes in the checkpoint store** ([`f36e0ed`](https://github.com/techempower-org/mempalace/commit/f36e0ed))
  The convo miner's preview path calls read_claude_code_jsonl with
  save=False, but the reader still opened the checkpoint store first: it
  created the store directory (0700) and a per-transcript lock file, and
  pruned checkpoints older than 30 days, a delete, before reading. A preview
  now skips the store entirely (no directory, no lock file, no prune) and
  reads the file in full, as it already does when the store cannot be used.
  Found by a downstream test that runs the real miner with --dry-run in a
  temporary HOME and requires every file to stay unchanged.

  *Tests:* 3 cases (test_jsonl_checkpoint.py), all red on the previous reader
  *Files:* `mempalace/jsonl_checkpoint.py`, `tests/test_jsonl_checkpoint.py`


- **kg-backfill-dash.sh reads its DSN from the daemon's env file, not a vault item that never existed** ([`a041c2e`](https://github.com/techempower-org/mempalace/commit/a041c2e))
  The script's third DSN source was a vault item read with the vault CLI's
  notes command. No such item exists, and no vault item holds a DSN (the
  palace role's items hold its password), so on a host without
  ~/.mempalace/dsn.env the script always stopped with "not set", and its
  message sent the operator to create a second copy of the secret. The third
  source is now the daemon's own env file (PALACE_DAEMON_ENV, default
  ~/.config/palace-daemon/env): only its MEMPALACE_POSTGRES_DSN= line is read,
  as sourcing would read it (the last assignment wins; indentation, an
  optional export and trailing blanks are allowed; one matching outer quote
  pair is removed, so a libpq DSN keeps dbname='x'), and the file is not
  sourced. A DSN in the caller's shell still wins, then the operator's
  ~/.mempalace/dsn.env.

  *Tests:* 12 cases (test_kg_backfill_dash.py), a fake python3 on PATH standing in for the renderer
  *Files:* `scripts/kg-backfill-dash.sh`, `tests/test_kg_backfill_dash.py`


## [2026-12-20]


### Added


- **a phase-reporting mine dumps every thread's stack to `<phase file>.stack` on SIGUSR1** ([`fbc8d22`](https://github.com/techempower-org/mempalace/commit/fbc8d22))
  The 11 h 26 m wait in #548 left no stack: `strace` lost the race and
  `py-spy` was not in the daemon venv. The phase file (#564) says which
  phase a mine is in, not what it is blocked on.

  With `MEMPALACE_MINE_PHASE_FILE` set, the first phase report now arms
  `faulthandler` on SIGUSR1, writing all thread stacks to
  `<phase file>.stack`, and the phase record names it (`stack_file`,
  `stack_signal`). `kill -USR1 <pid>` then dumps the stack; the handler runs
  from C, so it works while the main thread is blocked in a socket read and
  needs no ptrace permission. The stack file is created fresh for each mine,
  and only in a directory that belongs to the miner's user and that nobody
  else can write to. Where it cannot be armed (no SIGUSR1, another kind of
  directory, open failed) the phase report still lands without the two
  fields, and SIGUSR1 keeps its default action, which ends the mine: signal
  only a mine whose record names `stack_file`. A forked child shares the
  stack file, so signal the `pid` in the record, and only while that pid is
  still this mine. `stack_file` is an absolute path, and a count passed to
  `report` never replaces a field of the record. Unset, nothing changes.
  The daemon side that sends the signal is palace-daemon's.

  *Tests:* 15 new cases in test_mine_phase (the record is complete with and without a stack file; SIGUSR1 writes a stack naming the running test into the named file, and later reports neither truncate it nor stop naming it by path; the dump holds every thread; an existing entry at the stack name, a pipe too, gives way to a fresh private file; a directory that is not the miner's own is not armed; a bare file name works)
  *Files:* `mempalace/mine_phase.py`, `tests/test_mine_phase.py`


- **Verbatim always gets a mechanism, a property test that every mined drawer is a span of its source** ([`e0a49a7`](https://github.com/techempower-org/mempalace/commit/e0a49a7))
  CLAUDE.md's first design principle, Verbatim always, said "Mechanism: none
  yet". tests/test_verbatim_always.py now checks it for the project miner and
  the conversation miner: every drawer's text, with each redaction placeholder
  read as "some non-empty text was here", must be one contiguous span of the
  normalized source. Normalized is named per miner and is the only change
  allowed: a project file as the miner reads it, stripped at both ends; a
  transcript as normalize() renders it; NUL removed in both (the backends
  refuse it). Sources are generated with hypothesis (punctuation, unicode,
  tabs, long lines, a fake AWS-shaped key built at run time); two fixed
  sources prove the check is not vacuous (several drawers each, one with a
  placeholder, the raw key nowhere) and that the union of the places their
  drawers could sit covers every source character but line breaks (a span
  check alone cannot see text lost at a drawer's edge). Both checks are
  membership: a drawer equal to another span of the source passes, and one
  stored copy of repeated text covers every occurrence; the fixed sources use
  unique lines so each drawer has one place. The matcher has
  its own controls: a dropped word (also one beside a placeholder), a changed
  space, a reordering and a changed letter all fail; a placeholder stands only
  for a span the redactor replaces wholly with exactly it.
  Found by the property, kept as a stated bound: the conversation miner's
  paragraph chunker splits on blank lines, strips each paragraph and rejoins
  them with one blank line, so a longer run of blank lines, or indentation at
  a paragraph's start, is not stored as written (every word is). The test
  reads paragraph breaks as one blank line on both sides for that miner only,
  and a strict xfail pins the exact form so it turns red when fixed.
  Bound: it checks the two miners' write paths on the test backend (chroma),
  not every source format normalize() reads, and not the closets.

  *Tests:* 9 cases (test_verbatim_always.py), 3 of them hypothesis properties, 1 a strict xfail naming the bound
  *Files:* `tests/test_verbatim_always.py`, `CLAUDE.md`


### Fixed


- **The hybrid strategy's graph arms run in production (vector seeds and drawer-prefixed graph sources)** ([`61bfdec`](https://github.com/techempower-org/mempalace/commit/61bfdec))
  Issue 768. The hybrid merger seeded AGE expansion with h.get("id"),
  but vector hits carry the parent-resolved drawer_id and no id, so
  vector-seeded expansion never ran. Vector hits now keep the stored row
  id (a chunk's own id, the graph's node id) as the internal
  `_stored_drawer_id`, stripped before results are returned, and the seeds
  come from it. The triple worker writes a RELATION's source as
  "drawer:<stored id>": seeds now match that form as well as a plain id,
  and both expansions (seeded and query NER) return plain drawer ids, so
  the drawer fetch (WHERE id = ANY) finds the rows. Before, the
  prefixed ids matched no row and both graph arms added nothing. The
  live palace was sampled read-only on 2026-12-20: every sampled source
  was `drawer:drawer_...`. Now that these arms add rows, a graph row also
  obeys the caller's `source_file` filter, as the keyword arm's rows do,
  and seed ids, and the entity names read back for the second query, are
  checked before the graph clause is built.

  *Tests:* 12 cases (test_hybrid_graph_seeds.py), 8 red before their fix, 4 pins
  *Files:* `mempalace/searcher/query.py`, `mempalace/searcher/candidates.py`, `mempalace/searcher/sqlite_bm25.py`, `tests/test_hybrid_graph_seeds.py`


- **`--mode auto` tries hybrid when bm25-fast filled the limit but found nothing curated** ([`50b4370`](https://github.com/techempower-org/mempalace/commit/50b4370))
  `--mode auto` picked its route on hit count alone: when bm25-fast
  returned at least `--limit` hits it was served as-is, even when its deep
  fetch held no curated (`file`/`memory`) hit. Measured on wing `2g`, the
  query `cmhs inbound parameter handler binary` had no curated hit within
  depth 30 on bm25-fast and curated hits at ranks 14, 15, 24, 25 and 30
  on hybrid.

  Now a full fast list with `curated_first_rank: null` also tries hybrid,
  and hybrid is returned (labelled "hybrid (auto-fallback from
  bm25-fast)") only when it found a curated hit. Otherwise the fast list
  stands; a hybrid error keeps it and adds a "hybrid fallback unavailable"
  warning. Whichever list is returned, on a short fast list too, carries
  the other call's warnings after its own, each once. A degraded hybrid
  answer is named that way, since the daemon puts its reason in
  `warnings`. `--mode fast` never reaches this path.

  Cost: the fast list is already a complete answer there, so the try is
  one hybrid call at depth 30 under a 0.75 s wall-clock deadline, also
  sent to the daemon as `budget_ms` (a lower `--budget-ms` wins). When it
  runs out, the fast list is printed with a warning. So such a search takes
  up to 0.75 s longer than before, and on a wing where hybrid is slower
  than that (6.2 s was measured on `2g`, for two calls) the curated
  document is still not found by default. That is the trade for
  `palace-pre-mutation-query.sh`, which runs the auto route under a 2 s
  limit. `PALACE_AUTO_CURATED_TIMEOUT` sets the seconds; 0 turns the try
  off.

  *Tests:* test_auto_curated_deadline.py; 3 new cases in test_cli_daemon.py (TestCmdSearchAutoFallback)
  *Files:* `mempalace/cli/cmd_sync.py`, `tests/test_auto_curated_deadline.py`, `tests/test_cli_daemon.py`


- **The batched KG write-through commits once its open transaction is 5 s old** ([`5c8a325`](https://github.com/techempower-org/mempalace/commit/5c8a325))
  The batched MENTIONS write-through committed once per write-through call.
  On the production graph one KG transaction stayed open 3-4 minutes
  (familiar, 2026-09-28), and its lock on the Drawer table queued the
  CREATE UNIQUE INDEX of a new KG connection and timed out the daemon's
  kg_stats. Slices of at most 100 drawers (#644) and one UNWIND per drawer
  (#581) shortened that, but the bound was still drawers times per-drawer
  cost, which a loaded host stretches.
  The hook now also commits as soon as its open transaction is 5 s old
  (max_transaction_seconds): a fast slice still costs one commit (the #491
  win), a slow one a commit every 5 s, and a statement error's rollback loses
  at most that window's edges instead of the slice's.
  Not changed: the mine lock is still held while the write-through runs, so
  total mine time is the same; the setup-time index lock_timeout is #657.

  *Tests:* 3 new cases (test_kg_writethrough_batch.py)
  *Files:* `mempalace/kg_writethrough.py`, `tests/test_kg_writethrough_batch.py`


- **The hybrid graph arm and RRF fusion no longer collapse live-filed drawers of one source** ([`3262584`](https://github.com/techempower-org/mempalace/commit/3262584))
  Drawers filed live (file_conversation_exchange, add_drawer, diary
  writes) share a source_file and are each chunk 0. The union merger keys
  a candidate on the resolved drawer id, full path and chunk index (fork
  PR 731, upstream 83cb12ac), but the hybrid merger's graph arm and RRF
  fusion still keyed on (source_file_full, chunk_index): a second live
  drawer of one source was dropped from the graph arm and fused into the
  first by RRF. The three sites now share one key, `_candidate_drawer_key`.
  The graph arm reads the stored chunk row, so it resolves the parent id
  the vector arm reports (_result_drawer_id) and its hits carry it as
  drawer_id, as vector hits do; a chunk the vector arm already surfaced
  is still not re-added, nor is a chunk a hit surfaced without a drawer
  id: its path blocks the graph row, as on the union arm.

  *Tests:* 9 cases (test_hybrid_graph_dedup.py), 4 red before the fix and 1 red against the shared key alone
  *Files:* `mempalace/searcher/ranking.py`, `mempalace/searcher/candidates.py`, `mempalace/searcher/sqlite_bm25.py`, `tests/test_hybrid_graph_dedup.py`


- **a key literal under source_file, source_path or an id is redacted unless the value is a path, and a conflicting quote tail never hides the next named byte array** ([`d156de0`](https://github.com/techempower-org/mempalace/commit/d156de0))
  Two gaps in the byte-array rule (#746), found by its post-merge review.
  - Identity fields (source_file, source_path, drawer_id, id, ids) skipped the
    byte-array pass by key alone, so a key literal written into one of them was
    stored raw, and a spaced source_file was exempt whatever it held. The
    exemption now holds only for a value on one line with a path separator
    (/ or \) before its first bracket: absolute, relative, UNC and URI paths
    keep it, because a path is the drawer's identity and must not be rewritten.
    A key statement ("GROUP_KEY=[...]", "notes:KEY = [...]", one with a
    trailing // comment) has no separator before its array and goes through the
    byte pass. Bound: a path whose own name spells a key-named byte array keeps
    it ("/GROUP_KEY = [...]" is such a path).
  - A tail with conflicting quote styles ('b [ c' after a Rust lifetime) found no
    closer in one reading and ran to the end of its line, taking in the opener of
    the next named array ("OTHER_KEY = [") while that array's values sat on the
    next lines; the scan resumed after the opener and never redacted them. When a
    span takes in the opener of a named array, the span now grows to that array's
    own end, so it only ever covers more. Every opener in the span is tried
    once in one forward pass with no budget, so openers in a comment or string
    cannot use up a count and hide the array after them. An unnamed array does
    not grow it. Measured on opener-dense input: about 1.2 us per character at
    25k, 49k, 99k and 197k characters (linear).
  The raw-tail case of #767 (a prefix redacted, a later value left) is unchanged
  and stays a strict xfail.

  *Tests:* test_redact_byte_arrays.py (a key literal in each identity field that is no path; paths of four kinds keep their bytes; a path over two lines; the 'b [ c' shape with its exact output; a swallowed array past a char literal; 300 openers in a comment; a swallowed brace array and a later array; relative, UNC and URI paths; a trailing-comment key statement; an unnamed array does not grow the span; a two-array control)
  *Files:* `mempalace/redact.py`, `tests/test_redact_byte_arrays.py`


- **A fork-change entry with an unknown bucket or no area now fails the loader and check-docs** ([`c8c4a91`](https://github.com/techempower-org/mempalace/commit/c8c4a91))
  An entry with `bucket: Bogus` passed `check-docs.sh` locally and in CI,
  and the renderer filed it under a section nobody reads. The loader now
  refuses any bucket other than Added, Changed, Fixed or Performance, and an
  entry whose area is missing or empty. The area itself stays free text: the
  248 entries use 27 names, so the README now calls its list the common
  ones. The README also says that a pull request is never checked for a
  stale render (CI renders after the merge).

  *Tests:* 9 cases (test_fork_changes_loader.py TestValidation)
  *Files:* `scripts/fork_changes.py`, `tests/test_fork_changes_loader.py`, `docs/fork-changes/README.md`


- **A pytest run with no test no longer leaves an empty mempalace_session_ dir in TMPDIR** ([`9a94b92`](https://github.com/techempower-org/mempalace/commit/9a94b92))
  tests/conftest.py makes the session's HOME with mkdtemp when it is
  imported, and only the session fixture's teardown removed it. A run that
  sets up no test never sets that fixture up: --collect-only, a -k that
  selects nothing, a collection error, or a nested pytest that a test
  starts. Each left an empty mempalace_session_<random> directory behind;
  one host collected 213 in a night. The directory is now also removed at
  process exit (atexit), whatever ran. A process killed with SIGKILL still
  leaves it.

  *Tests:* 2 cases (test_session_tmp_cleanup.py)
  *Files:* `tests/conftest.py`, `tests/test_session_tmp_cleanup.py`


## [2026-12-19]


### Added


- **Tests that a crash mid-mine leaves the palace untouched, and that no new code drops a collection** ([`7e6bdb2`](https://github.com/techempower-org/mempalace/commit/7e6bdb2))
  CLAUDE.md's "Incremental only" rule (never destroy existing data to
  rebuild; a crash mid-operation leaves the existing palace untouched) had no
  mechanism. `tests/test_incremental_only.py` adds two.

  Crash injection: a project is mined, two files are added, and the second
  mine runs through a collection whose upsert raises part-way through. Cases:
  before the first new write; inside the first new file, after one of its
  sub-batches; later; and inside a file with the miner's partial-file cleanup
  failing too, so the file really is left half-written. In every case each
  drawer that existed before keeps its id, text and metadata. A rerun
  completes to exactly the drawers one clean mine of all four files makes.

  A source scan (`ast`) lists every call that drops a collection, a table or
  a graph, and every SQL string that does (`DROP TABLE`, `TRUNCATE`,
  `drop_graph(`). Each site must be on a list, with its reason: the backends'
  own delete verbs, repair's rebuild and temp cleanup, and the AGE graph's
  test reset. A new site fails, and so does a listed site that no longer
  exists. A positive control proves the scan sees each kind and ignores
  `ContextVar.reset(token)` and the word "truncate" in prose.

  *Tests:* 7 cases in 4 functions (test_incremental_only.py)
  *Files:* `tests/test_incremental_only.py`, `CLAUDE.md`


- **The test suite fails any test that connects to a host other than this machine** ([`6c7b7e6`](https://github.com/techempower-org/mempalace/commit/6c7b7e6))
  CLAUDE.md's "Privacy by architecture" rule (no telemetry, no phone-home)
  had no mechanism. Now the suite refuses, for the whole session, a Python
  socket connect to an address that is not this machine: loopback,
  unspecified addresses and Unix sockets pass. The refusal raises an OSError,
  so the caller sees what it would see offline, and it is recorded. A test
  with a recorded attempt fails at teardown, so a client that swallows the
  error (telemetry clients do) still fails the run. An attempt made between
  tests (a background thread) fails the next test, and its message says so.
  A test that must reach the network says so with `@pytest.mark.network`. The
  modules that load the real ONNX embedder carry the marker, because a cold
  model cache downloads the model. The hosts named in the operator's own test
  service variables (`TEST_*_DSN`/`_URL`, `MEMPALACE_*_LIVE_DSN`/`_URL`) are
  allowed.
  Known limit: only Python-level sockets are seen. A client whose sockets live
  in C (libpq under psycopg, grpc core) is not covered; those connect only
  where those variables point them.

  *Tests:* 12 cases (test_no_network_guard.py)
  *Files:* `tests/_no_network.py`, `tests/conftest.py`, `tests/test_no_network_guard.py`, `pyproject.toml`, `CLAUDE.md`


### Changed


- **The pg-upgrade runbooks check the KG extraction queue itself, and only after the workers restart** ([`5ddbcb5`](https://github.com/techempower-org/mempalace/commit/5ddbcb5))
  Smoke test 15 of both pg-upgrade runbooks (pg-major and pg18-age1.7),
  "KG extraction queue resumes", said to watch `/backfill-age/status` for
  `unprocessed_drawers` decreasing. That route reports the AGE backfill
  (`mempalace.backfill_age` workers), not the extraction queue the
  `kg-extract` workers drain. Since palace-daemon #411 it also leaves the
  field out (`breakdown_pending: true`) right after a restart, and a cached
  value can be served up to three TTLs old while a refresh runs. An operator
  following the old row could read a healthy queue as stalled, or a stalled
  one as healthy.

  Test 15 now queries `mempalace_kg_extraction_queue` directly, twice, 5 minutes
  apart: the total completed without error must grow and the pending count must
  not. An empty queue proves nothing, so the row says to keep the idle sample as
  the baseline, check the daemon logged `EXTRACTION_QUEUE=on`, and enqueue one
  test drawer before the second sample. It is marked
  post-cutover only, after the phase that restarts extraction, since the
  pre-cutover gate ran before the workers were back and could not pass. The
  pre-flight pause step now says to confirm the stop with `systemctl
  is-active`, because the backfill status route cannot see those units.

  *Tests:* none (docs only)
  *Files:* `docs/operators/2026-05-26-pg-major-upgrade-plan.md`, `docs/operators/2026-05-26-pg18-age1.7-upgrade-plan.md`


### Fixed


- **A resumed transcript parse peaks at about 2x its transcript (about 3x for user-heavy text) plus O(tail), not 7x** ([`402cdd6`](https://github.com/techempower-org/mempalace/commit/402cdd6))
  A resumed mine of a growing Claude Code transcript reads only the bytes
  after its checkpoint, but its parse still held a whole-transcript-sized
  state beside the transcript it returns. The checkpoint stored every
  message, and a resume held the decompressed record and the parsed one at
  once, rebuilt the message list, re-joined it, then serialised it all again
  to save. Checkpoint format 3 keeps the blocks that can no longer change
  (every block but the last) as pieces of text: assistant and tool text
  literal, user text raw, so the speller in force at read time still decides
  it, as in a full read. Only the last block's messages are fold state. The
  record (a magic line, a JSON header, the pieces' UTF-8 bytes and an HMAC
  trailer) is read and written a piece at a time. A resumed read of an
  8.6M-character fake peaked at 59.5 MiB before (3.4x its result) and 35.3
  MiB after (2x: the stored text once plus the transcript; mostly user text
  peaks at about 3x, because its raw and spellchecked forms are held while
  joining, pinned by a test); the fold holds at
  most 10 messages instead of 808. A format 2 checkpoint is read in full once.

  *Tests:* tests/test_mine_resume_memory.py (45: the peak bound, a user-heavy 3x bound, the fold bound, the speller at read time, 40 render-equivalence cases, a lone surrogate); tests/test_jsonl_checkpoint.py schema cases for format 3


- **the nightly dream re-checks every accepted finding against the night, applies one that is no longer detected, and names the files of one that still is** ([`2fc7b64`](https://github.com/techempower-org/mempalace/commit/2fc7b64))
  An accepted finding was applied only in the symlinked near-duplicate case;
  every other accepted id waited forever as "needs a lane: not mechanical",
  even after a lane's edit had removed it. `run()` now keeps tonight's
  findings by id, decided ones included, and `apply_decisions()` re-checks
  each accepted, not yet applied id against them. If its kind's producer ran
  complete tonight (the inventory's kinds always; `contradiction` only when
  the judge ran, not skipped, stopped or off) and the finding is gone, it is
  applied, with `result` "no longer detected on <day>; the finding is gone
  from <sources>". If it is still detected, it waits with "still detected in"
  its files, each marked "edited after acceptance; the finding persists" or
  "not edited since acceptance" (file mtime against the decision's `at`), so
  the lane can tell whether its edit reached the files the scan reads. If its
  kind did not run complete, it waits as "not re-checked tonight: <kind>
  producer incomplete". The symlinked near-duplicate case is unchanged.

  *Tests:* 7 functions (test_dream_nightly.py)
  *Files:* `mempalace/dream/nightly.py`


- **a re-mine keeps a drawer's judged_class / judged_at / judges, and new text under a judged drawer is marked for a re-judge** ([`7628458`](https://github.com/techempower-org/mempalace/commit/7628458))
  A re-mine re-files a drawer under the same id with metadata built from the
  source alone. The postgres upsert set metadata = EXCLUDED.metadata, so a
  drawer flagged chatter or stale lost its three judged keys and came back into
  default search on the next nightly mine of a growing transcript (#639).
  Every backend now follows one rule (mempalace/backends/judged.py):
  - a judged key the stored row has and the incoming metadata does not set is
    carried forward; a key the incoming metadata sets wins; every other key is
    replaced as before;
  - when the text under a judged drawer changes and the write brings no new
    verdict, the flag stays and judged_rejudge is set to the judged_at it no
    longer covers. A drawer needs a re-judge while judged_rejudge equals its
    judged_at; a later verdict writes a new judged_at, so the mark goes stale
    without a delete.
  postgres does it inside its upsert statement (no extra round trip);
  sqlite_exact and rust_exact read the stored row inside the write transaction;
  pgvector, qdrant and milvus read the stored rows by id before the replacing
  write (one get per upsert, not atomic with it; the incoming text is compared
  after the backend's own NUL/surrogate cleaning). Chroma's upsert already keeps
  omitted keys, so the flag survives there; chroma sets no re-judge mark (a read
  before every chroma write broke its lock and fake-collection contracts; the
  production palace is postgres). Metadata-only update() already merged on every
  backend; a document update on sqlite_exact and the get-merge-upsert backends
  now marks too.
  The project miner re-files a changed source by deleting its drawers and
  inserting the fresh chunks, so the upsert there found no stored row to carry
  from. Both of its write paths (process_file and the prepared-file path) now
  go through one step (_purge_for_rebuild). On a backend whose upsert carries
  the stored keys itself (postgres), only the drawers the fresh chunks do not
  reuse are deleted and the rest are rewritten in place, so the statement
  carries their verdicts atomically: a triage write made while the mine runs
  is neither undone nor lost. Elsewhere every drawer of the source is deleted
  after its judged rows are read (snapshot_judged), and the same rule is
  applied to every fresh chunk whose drawer id comes back
  (carry_from_snapshot); a verdict written between that read and the insert is
  those backends' stated non-atomic bound. A chunk that is gone keeps nothing.
  A failed or incomplete read (metadata that does not line up with its ids, a
  flagged row that does not come back) deletes nothing and the next mine
  retries. Bound: when the rebuild
  itself fails after the purge, its cleanup deletes the source's drawers and
  the flags go with them, as the drawers do. The incremental convo miner
  already upserts over existing ids, so the backends' carry covers it.
  A document update on postgres goes through the base read-merge-upsert. It
  used to copy the judged keys it had read, so a verdict written between that
  read and the write was replaced by the older copy, and the new text was not
  marked. A collection whose upsert carries the stored keys itself (postgres)
  now gets none of them copied: the statement carries the current verdict and
  marks the text. An id repeated in one batch carries from its earlier
  occurrence, as a sequential write would, a verdict the earlier one brings
  included. Bound: on pgvector, qdrant and
  milvus the carry is a read and then a separate write, so a verdict cleared in
  between can come back; closing that needs a version check in each adapter.
  Bounds of the atomic-carry rebuild (review round 2): it carries verdicts by
  drawer id and is not an atomic source rebuild. The gone ids are deleted
  before any fresh chunk is written; if that delete fails, nothing is written
  and the next mine retries, but a backend that commits part of a delete
  before raising can lose some gone rows. A drawer whose id changes (the
  source is filed to another room, or its chunks shift) is a new drawer: the
  old id is deleted and its verdict is not carried. Two mines of one source
  rely on the mine lock to serialize the check, delete, write and cleanup;
  without it, mines that pick different rooms can interleave into a mixed
  state.

  *Tests:* test_judged_keys_survive_upsert.py (one scenario on sqlite_exact, rust_exact, qdrant, pgvector, milvus-lite; chroma keeps the flag; the update merge; a repeated id), three postgres cases in test_backends_postgres.py (one a verdict written mid-update), and test_judged_keys_survive_purge.py (both project-miner paths, a changed chunk, a gone chunk, a failed or incomplete read, paging, a verdict written while a mine runs on an atomic-carry store, only gone chunks deleted there)
  *Files:* `mempalace/miner.py`, `mempalace/backends/judged.py`, `mempalace/backends/base.py`, `mempalace/backends/embedding_wrapper.py`, `mempalace/backends/postgres.py`, `mempalace/backends/sqlite_exact.py`, `mempalace/backends/pgvector.py`, `mempalace/backends/qdrant.py`, `mempalace/backends/milvus.py`, `tests/test_judged_keys_survive_upsert.py`, `tests/test_backends_postgres.py`, `tests/test_judged_keys_survive_purge.py`


## [2026-12-18]


### Added


- **The convo miner reads session transcripts compressed to `<session>.jsonl.zst`, under the original `.jsonl` identity** ([`e2f4c84`](https://github.com/techempower-org/mempalace/commit/e2f4c84))
  A transcript retention job may compress a fully mined session file and
  delete the original. The convo miner and mine_sessions now read
  <session>.jsonl.zst in its place: source_file is recorded as the .jsonl
  path and source_mtime as the mtime of the file read, which the zstd tool
  copies from the original. Moving a mined transcript to .zst is therefore
  not a re-mine, and a .zst mined from scratch gives the drawers its .jsonl
  gives (ids, text, metadata). A writer that does not keep the mtime costs
  one pass that refreshes the recorded mtime; drawer ids are positional, so
  nothing is duplicated. A .zst beside its live .jsonl is not scanned.
  Every mtime read of a source (the skip test, the in-lock recheck, the
  sentinel, filing) and sync's presence check go to the file that holds the
  transcript now, so sync does not prune a compressed transcript's drawers
  as missing. A .zst that cannot be read in full (a truncated or corrupt
  stream, bytes after the last frame, output past the streaming bound, or no
  zstandard package) raises CompressedSourceError, which is not an OSError:
  the file is reported, the mine ends with its failed-files error, and the
  file is never recorded as mined. The python zstandard readers return a
  truncated frame's bytes without an error, so the reader checks every
  frame's end itself. zstandard is a new optional extra, mempalace[zstd].

  *Tests:* 13 functions (test_convo_zst.py), 15 perturbations red
  *Files:* `mempalace/compressed_source.py`, `mempalace/convo_miner.py`, `mempalace/normalize.py`, `mempalace/palace/mined.py`, `mempalace/sync.py`, `pyproject.toml`


- **`mempalace mined-status`: does the palace hold a complete, current mine of each transcript** ([`854e64f`](https://github.com/techempower-org/mempalace/commit/854e64f))
  A read-only verb for a transcript retention job, which may compress or
  delete a share copy of a session only once the palace has fully mined it.
  For each session file named (or found under a named directory) it reports
  the session id, the share path, the palace's copy and one of current,
  stale, never or unverified. current is the convo miner's own skip test on
  the palace's copy: a complete pass at the current normalize and chunker
  versions whose recorded mtime matches the copy's within 1 ms. With
  --share-root, each path is a copy on a share laid out
  HOST/PROJECT/SESSION.jsonl (or .jsonl.zst, compared decompressed); it maps
  to PROJECTS_ROOT/PROJECT/SESSION.jsonl (default ~/.claude/projects), else
  to a SESSION.jsonl found exactly once under it, and reads current only
  when the palace's copy is current and the share copy's bytes are a prefix
  of it, so a line appended on the share after the mine reads stale. stale
  means the miner would mine the copy again or the share copy differs.
  never means no ledger row (the reason says when other drawers name the
  file) or no palace copy. unverified means the answer could not be proven:
  the ledger or its source manifest could not be read, a file or directory
  cannot be read, two palace copies share the name, the palace's copy
  changed during the check, or the daemon route, whose mempalace_mined
  reports only the newest mtime per source and so can prove never and stale
  but not current; a malformed answer, or one that lists fewer sources than
  a wing holds, proves neither, so every file reads unverified then. A file
  whose path the write boundary stores rewritten is found by its source_key,
  as the miner finds it. prefetch_mined_set gains three optional arguments
  for this, all off for the miner: seen, strict and by_key. Exit 0
  when every file is current, 1 when any is stale or never, 2 when any is
  unverified, the palace cannot be opened, or on a usage error.

  *Tests:* 52 functions (test_cli_mined_status.py) and a mined-status row in the palace exit-code table
  *Files:* `mempalace/palace/mined.py`, `mempalace/cli/cmd_query.py`, `mempalace/cli/parser.py`


- **A calibrator fit script, an operator guide, and one fitted reference calibrator shipped as opt-in data (no default)** ([`8e2a330`](https://github.com/techempower-org/mempalace/commit/8e2a330))
  The confidence-calibration plumbing (#167) had no way to produce a
  calibrator. `scripts/fit_calibrator.py` runs a probe set against a
  palace's search, fits an isotonic calibrator and reports Brier and ECE
  before and after; `docs/operators/fitting-a-calibrator.md` explains the
  procedure and how to read the report. One fitted calibrator,
  `mempalace/data/calibrators/calibrator_v1.json` (939 samples, fitted
  2026-09-10 on one production palace), ships as a reference. It is not a
  default: with neither `MEMPALACE_CALIBRATION_PATH` nor `calibration_path`
  set, search emits no `confidence` field, as before, because a calibrator
  fitted on one corpus would silently change every other palace's scores.

  *Tests:* 24 functions (test_fit_calibrator.py), 3 perturbations red
  *Files:* `scripts/fit_calibrator.py`, `docs/operators/fitting-a-calibrator.md`, `mempalace/data/calibrators/calibrator_v1.json`


- **auto-query fires on design intent (design, propose, a new hook/guard/tool) and searches all wings for prior art** ([`c309d0b`](https://github.com/techempower-org/mempalace/commit/c309d0b))
  A turn that proposes a new mechanism ("design a check for ...", "I propose
  ...", "add a new guard that ...") often repeats work already decided or
  built elsewhere, and none of the existing signals fired on it: it names no
  entity, no identifier and no time. The classifier now has a design signal:
  - signals.design_phrase() matches design/redesign (and inflections),
    propose/proposal (and inflections) and "new" followed by mechanism, hook,
    guard, gate, check, tool, service, subsystem or protocol; the match is
    reported lowercased on SignalSet.design_phrase;
  - the signal adds 4, so it fires alone at the balanced threshold;
  - the router takes it right after an explicit request (priority 2.2) and
    runs an unscoped mempalace_search (limit 10, union candidates), since
    prior art for a design is rarely in the current project's wing;
  - the formatter's signal summary names the phrase, with whitespace runs
    collapsed so it stays one line;
  - the runner skips the identifier BM25-fast shortcut on a design route,
    so an identifier-only fast hit cannot stand in for the unscoped search
    (identifier routes keep the shortcut).
  Negative controls: plan, build, add, "new file", designer and purpose do
  not fire.

  *Tests:* 8 cases (TestDesign and a whitespace case in test_auto_query_signals.py, TestDesignRouting in test_auto_query_router.py, a design-vs-fast-route case in test_auto_query_quality.py)
  *Files:* `mempalace/auto_query/__init__.py`, `mempalace/auto_query/signals.py`, `mempalace/auto_query/router.py`, `mempalace/auto_query/formatter.py`, `tests/test_auto_query_signals.py`, `tests/test_auto_query_router.py`, `tests/test_auto_query_quality.py`, `mempalace/auto_query/runner.py`


### Changed


- **CI: the dispatch-only Windows and macOS jobs no longer fail the Tests run** ([`39854ad`](https://github.com/techempower-org/mempalace/commit/39854ad))
  `test-windows` and `test-macos` run only on a manual dispatch, so the merge
  gate never reads them, but a dispatch on a PR branch painted the head red
  for platform failures unrelated to the change: on Windows 13 test
  failures (POSIX path assumptions, a non-UTF-8 read, a file lock), on macOS
  psycopg tracebacks because the `[postgres]` extra is not installed there. Both jobs
  are now `continue-on-error`; their failing steps stay red in the jobs' own
  logs, and the workflow comment says to drop the flag once a job passes.

  *Tests:* none (workflow change; test_version_consistency.py still reads ci.yml)
  *Files:* `.github/workflows/ci.yml`


### Fixed


- **A strong vault value glued inside a longer token is redacted** ([`0ff37c0`](https://github.com/techempower-org/mempalace/commit/0ff37c0))
  The vault hash pass judges whole tokens, so a 10-character password glued
  after 9 letters (one 19-character token) was stored as written. The build
  now first writes `vault-hash-prefixes` (0600) beside the list: for each
  strong value of 10+ characters that can sit inside one token, a keyed hash
  of its first 10 characters with the lengths of the values that start that
  way, never a value. The hash pass slides one 10-character window per offset
  over every token of the widest cut, of any length, and on a prefix hit
  confirms the full value against the list at that prefix's lengths, so the
  value alone becomes `[redacted vault listed]` (the text around it stays).
  Work per write, per view of the text: at most one prefix hash per
  character, plus that prefix's lengths per hit, with every cache empty.
  Memoization is per call and bounded (each cache at most 16384 entries,
  emptied when full; tokens cached up to 64 characters): a repeated short
  token is probed once while its entry lasts, a longer one at every
  occurrence.
  Measured worst case 0.20 MB/s (every token a hit on a prefix with 40
  lengths); 1 MB of distinct 500-character tokens went from 0.65 s to 2.57 s.
  The prefix hash is keyed BLAKE2b under a key derived from the list key, so
  a prefix entry has no systematic relation to the list entry for the same
  text. Leakage beyond the list: how strong values group by prefix and the
  set of their lengths in each group (one prefix and one length are one
  entry, so not an exact count of values); and to a reader holding the key, a
  test of guesses at a value's first 10 characters alone.
  Generations: the list then gets two entries that name the prefix file (an
  older reader sees two more hashes of strings no token holds). A list that
  names a missing or different prefix file, as a build killed between the two
  writes leaves, fails closed until rebuilt; a list from an older build, with
  no prefix file, runs with no probe as before. `diff` does not count the two
  entries as vault values; a prefix file missing, unreadable, non-ASCII or
  not the one the list names makes it report the list stale (exit 1, with a
  line saying so), and the list's generation entry is left out of its counts.
  A warm reader sees the prefix file deleted, replaced or loosened at its
  next call, with no cache reset (the file is in the config signature).
  Not matched: a value holding a character that ends the widest token
  (whitespace, a quote, a comma, a backslash, a bracket), never inside one
  token, glued or not, and no other rule is promised to match it (one is
  matched only if it is also a configured `secret_vault_items` needle); a
  value under 10 characters glued to other text; a
  case variant or another Unicode normal form of a value (exact strings only).

  *Tests:* 52 cases in 28 functions (test_redact_glued_vault_values.py)
  *Files:* `mempalace/redact.py`, `mempalace/vault_hashes.py`, `tests/test_redact_glued_vault_values.py`


- **AGE `stats()` never walks the graph in a request path: a failed count is null with a reason, and the MCP server's KG statements time out after 5 s** ([`b6d8e08`](https://github.com/techempower-org/mempalace/commit/b6d8e08))
  The agtype `->>` reads in the AGE stats fast path failed, and each
  `stats()` fell through to a full graph walk (10-20 s on about 1.6M
  relation edges) under the instance lock, re-issued for hours after its
  callers had timed out. On AGE 1.6 they fail on every call, not only
  under load: an untyped key literal (`properties->>'valid_to'`) resolves
  to `agtype ->> agtype` and is parsed as agtype. The key is now typed
  (`properties->>'valid_to'::text`, about 7x faster than the
  `(properties::text)::jsonb->>` form, which is kept as a second try for
  an AGE without the text operator; a cancelled read is not retried).
  `stats()` now runs only the backing-table
  queries: a field whose query fails is null, with a `reason` naming the
  field and the error class (`expired_facts` is null with `current_facts`),
  and failed counts give an all-null envelope. The graph walks run only
  behind `stats(allow_slow=True)`, for offline tools. A label with no table
  yet (a fresh palace) counts 0 without a query. A dropped socket is
  reconnected once and otherwise raised, so `mempalace_kg_stats` still
  answers `backend_unavailable`. The MCP server's cached KG connection
  cancels any statement after 5000 ms (`MEMPALACE_KG_STATEMENT_TIMEOUT_MS`,
  0 lifts it); this bounds every KG tool on that connection, writes and
  `mempalace_walk_palace` included.

  *Tests:* 17 functions (test_kg_stats_no_walk.py) and a live-AGE test that fails if the fast path walks (test_knowledge_graph_age.py)
  *Files:* `mempalace/knowledge_graph_age.py`, `mempalace/mcp_server/_guards.py`


- **A key written as a byte-array literal is redacted when its name is a key name** ([`ae682a9`](https://github.com/techempower-org/mempalace/commit/ae682a9))
  A 32-byte firmware key written as a Rust `[u8; 32]` literal was stored as
  written: each element is one to four characters, so no shape matched it. The
  redactor now replaces an array of 8 or more byte values, 5 or more of them
  distinct by spelling, in square brackets or braces, with whitespace and
  comments (`#`, `//`, `/* */`) allowed around each comma, when the array's
  name is a key name. A byte value is 0-255 in decimal (leading zeros
  allowed), `0x` hex, C octal, Rust `0o` or `0b`, with an optional sign, an
  optional `u8`, `i8` or `U` suffix and an optional cast such as `(byte)`.
  Where text can be read two ways, every reading is tried and the one that
  redacts more wins. The name is found in the statement before the array, up
  to 256 characters back; it runs across line breaks and stops at `;`, `{` or
  `}`, with bracket, generic and paren groups and comments dropped (a `#`
  comment with or without a space after the `#`, but not a C preprocessor
  line such as `#define`; a Rust attribute `#[...]` is dropped as a group). A
  Rust path such as `alloc::vec::Vec::from(` is never taken for an operator.
  For a declaration (`=`, `:=`, `=>`) the left side is read whole and cut at
  its last single colon (a type annotation, or a statement above such as
  `x: int = 1`); the last word and the last word that is no declaration word
  (const, static, PROGMEM, private ...) of each reading are candidates, and
  any key name among them names the array, so
  `let secret: std::vec::Vec<u8> =`, `private = [` and
  `uint8_t key[16] PROGMEM = {` are named. For a label, either of the last two
  words on the label's own line after its last comma (a JSON key,
  `GROUP_KEY prefix:`, `GROUP_KEY was`; in `{"secret": 0, "pixels": [...]}`
  the name is `pixels`). A key name has a segment (split at `_ - .` and
  camelCase) that is key, secret, psk, seed, salt, token, password, cred, priv
  and the like, or ends in key, secret or token: `apiKey`, `signingKey`,
  `groupkey` are named; `keyboard_image`, and a `CRC_TABLE` after prose that
  says "key", are not. The span runs through the closing bracket; an array cut
  short by other text (`16 as u8`) runs on to its own closing bracket within
  4096 characters (brackets inside comments and quoted literals of up to 256
  characters are not counted; a quote is read both as a literal and as a Rust
  lifetime, and the later end wins), else to the end of its line. An ellipsis
  elides values: an array that closes after it is redacted through the
  closer, and only a quote with no closer after its `...` keeps it. A name
  that a shortened run brings within the 256 characters is found in the same
  call: the rule runs again in redact()'s settling loop, after the shapes, so
  a second call changes nothing. The placeholder is
  `[redacted bytes sha256:...]` and the name stays. An identity metadata
  field holding one identifier (source_file, source_path, drawer_id, ids),
  and a source_file or source_path with a space in it, never goes through
  this rule: a path whose name looks like a key-named
  array is the drawer's identity, and rewriting it would store a source
  that differs from the one its id derives from.
  Bounds: up to 7 bytes stay visible; an array with no key name stays (lookup
  tables, pixels and glyphs are byte arrays too); over-redacted, in the safe
  direction: a name ending in "key" such as `monkey_patch_count`, a type
  holding a key word (`let table: KeyTable = [`), and a list under a
  statement that ended at a line break (`key = "public"`, then a list on the
  next line: the same text continues in JavaScript, and a C++ initialiser
  often opens on the next line); a comment longer than 256 characters inside
  an array ends the match; left in clear (follow-up #767): a Rust lifetime
  and a single-quoted string holding `]` in one array's tail, which ends
  the array early. Cost: comments are bounded at 256 characters, the
  look back at 256 and the tail at 4096 per array, read at most twice; the
  whitespace gaps are not bounded. Isolated scaling tests measure each
  near-miss family, repeated openers inside one long `#` or `//` line comment
  included; no general bound is claimed beyond those.

  *Tests:* 145 cases in 52 functions (test_redact_byte_arrays.py)
  *Files:* `mempalace/redact.py`, `tests/test_redact_byte_arrays.py`


- **`mempalace search` leaves diff fragments, prompt echoes and tool receipts out, and still returns --limit real hits** ([`17bcd95`](https://github.com/techempower-org/mempalace/commit/17bcd95))
  Wake-up L1 and the auto-query hook drop exhaust (diff fragments, prompt
  echoes, tool receipts; #487), but `mempalace search`, the path an agent
  reads just before acting on a live host, still returned them: a search for
  a restart procedure came back with `=== DIFF:` fragments. Every search
  route now drops hits whose body is exhaust-shaped. Each asks once for
  the limit plus a small margin (half the limit, at least 3) and refills the
  freed slots from it; exhaust never adds a second backend call, because the
  pre-mutation hook searches on a latency budget and a deeper hybrid call
  costs seconds on a large wing (#533). When the margin is not enough, the
  search returns fewer hits. The daemon's fast and hybrid routes drop before
  their reserved curated slot, so the curated banner describes what the
  reader sees. Diary and bookkeeping-room hits are kept: search labels
  diaries, and one can carry a correction (#451). `--include-exhaust`
  restores the old output; the number left out is in `exhaust_dropped`
  and, unless quiet, on stderr.

  *Tests:* 23 functions (test_search_exhaust.py), 28 perturbations red
  *Files:* `mempalace/exhaust.py`, `mempalace/cli/cmd_query.py`, `mempalace/cli/cmd_sync.py`, `mempalace/cli/_hub.py`, `mempalace/cli/parser.py`, `mempalace/searcher/cli_search.py`


- **A palace-public declaration also leaves out a hidden custom field equal to a declared value** ([`c9a0dcf`](https://github.com/techempower-org/mempalace/commit/c9a0dcf))
  A vault item that keeps a public value in a hidden custom field, such as a
  WiFi network's name next to its password, had that value hashed, so every
  drawer that named the network was redacted. An item's "palace-public" text
  field now also leaves out each hidden field (type 1) whose value, trimmed,
  equals a declared value. Nothing else is demoted: a login password, its
  history, a TOTP seed, a card or identity number, and a text field under a
  secret label stay listed when they equal a declared value, and a label never
  demotes a value. The minimum hashed length stays 6.
  The match is exact and case-sensitive, against one declared token of the
  same item: a substring, a prefix or a case variant of a declared token
  leaves the hidden field listed, and so does a malformed declaration (not a
  string, a hidden field, another name).
  Known gap: a declaration lists tokens separated by whitespace or commas, so
  a hidden value that itself contains a space (a network named "Home Net")
  can never equal one token and stays listed. That over-redacts and never
  lets a value through; widening the grammar would be its own change.

  *Tests:* 32 cases in 10 functions (test_vault_hashes_coverage.py)
  *Files:* `mempalace/vault_hashes.py`, `tests/test_vault_hashes_coverage.py`


- **The convo miner stamps drawers with the mtime from before the read, so text appended during a mine is mined next run** ([`e235ece`](https://github.com/techempower-org/mempalace/commit/e235ece))
  The convo miner stat'ed each transcript again when it filed the drawers,
  after the read. An append that landed in between (a live session writing
  its transcript) was stamped as mined: the stored mtime equalled the
  file's, so the next mine skipped the appended text until the file changed
  again. The mine loop now takes the mtime once, before the read, and every
  stamp of the pass uses it: the shared and private drawers, the manifest,
  and the sentinels for empty, unreadable, zero-chunk and duplicate files.
  An append in that window leaves the stored mtime older than the file, so
  the next mine reads it. The project miner already pairs the mtime with
  its read (#22). Callers outside the loop that pass no mtime keep the
  stat-at-filing behaviour. A file that cannot be stat'ed before the read
  is left for the next mine.

  *Tests:* 8 functions (test_convo_mtime_before_read.py), 12 perturbations red
  *Files:* `mempalace/convo_miner.py`


- **a test guard refuses sibling imports through the tests namespace, and the two left are loaded by file path** ([`070eb9b`](https://github.com/techempower-org/mempalace/commit/070eb9b))
  tests/ has no `__init__.py`, so `tests` is a namespace package over every
  sys.path entry with a tests/ directory, and the editable install puts the main
  checkout on sys.path. `from tests.test_x import Y` run from another tree loads
  the main checkout's test_x (#546). #545 fixed the first site; the new
  tests/test_no_sibling_test_namespace_imports.py walks every test module's AST
  (tests/benchmarks excepted, a regular package run on request) and fails on an
  import of `tests` or `tests.*`, or an `import_module("tests…")` call, with a
  positive control for each form. It found two more: test_kg_normalize.py and
  test_wing_split.py imported fakes from tests.test_rooms; both now load it by
  file path.

  *Tests:* 2 new cases (tests/test_no_sibling_test_namespace_imports.py)
  *Files:* `tests/test_no_sibling_test_namespace_imports.py`, `tests/test_kg_normalize.py`, `tests/test_wing_split.py`


- **the failure-shape recall harness ranks the record's own drawer, not any drawer that names its slug** ([`6d03565`](https://github.com/techempower-org/mempalace/commit/6d03565))
  scripts/failure_shape_recall.py's rank_of matched the expected slug anywhere in a
  hit's JSON. Session transcripts mined into the wing under test discuss the records
  and once held the trigger table itself, so a conversation about a record scored as
  the record (#539: six B-blind rank-1 hits were that day's transcripts). A rank now
  counts only a hit whose source file is <slug>.md; the old any-mention rank is
  printed beside it as a `mention` column and never scored. The corpus control uses
  the record rank too. docs/failure-shapes/README.md now says never to paste a
  trigger table into a session mined into the wing under test.

  *Tests:* 3 new cases, 1 updated (tests/test_failure_shape_recall.py)
  *Files:* `scripts/failure_shape_recall.py`, `tests/test_failure_shape_recall.py`, `docs/failure-shapes/README.md`


- **drawers above chunk_size are redacted whole before splitting, so no secret straddles a cut** ([`6c03766`](https://github.com/techempower-org/mempalace/commit/6c03766))
  add_drawer, update_drawer and diary_write split text above chunk_size at
  fixed offsets, and the backend redacts each stored chunk on its own (#596).
  A secret that crossed a cut reached the redactor as two fragments, and a
  fragment shorter than its rule's minimum was stored as it was. A fake
  GitHub-shaped token placed across the first cut leaked at 21 of 39 cut
  positions.
  The new mempalace/chunk_split.py redacts the whole text once and then splits
  it: on whitespace within the last quarter of chunk_size when there is any,
  never inside a placeholder, and at chunk_size for a run with no whitespace.
  A chunk that starts with a placeholder runs to its end, even past
  chunk_size, so a placeholder is never cut at any chunk size.
  All three writers use it. A drawer's id is still computed from its content
  as given. add_drawer's idempotency check counts a chunked drawer as
  already stored only when every chunk id of its new layout, or of the old
  fixed-offset layout, is present. So content stored before this change is
  not written a second time when it is added again. A torn write made after
  this change, one that left only some rows, is written again, not taken for
  done. Every new split row records split_total, the count of its own layout:
  where the layouts overlap, a torn new write that kept rows 0..n-1 fills every
  id of an n-row old layout, and a layout counts as stored only when no row of
  it names a different total. Rows written before the marker carry none and
  are still judged by their ids alone, so a torn write from before this change
  can still pass as an old layout; this change does not repair or prove those.
  add_drawer and an oversized diary_write report success, and update_drawer
  deletes the stale rows, only after every new row reads back holding this
  write's document and its split_total. A failed update keeps the stale rows,
  but rows it did write may already hold new text until it is retried.
  A check that judges each stored row on its own cannot see such a secret
  either; drawers already stored this way need a separate repair.

  *Tests:* 33 cases (tests/mcp/test_chunk_split_redaction.py)
  *Files:* `mempalace/chunk_split.py`, `mempalace/mcp_server/tools_write.py`, `mempalace/mcp_server/tools_diary.py`, `mempalace/mcp_server/_guards.py`, `tests/mcp/test_chunk_split_redaction.py`


## [2026-12-17]


### Fixed


- **short all-digit vault values are context-only; typed metadata skips the vault-hash pass** ([`41e097a`](https://github.com/techempower-org/mempalace/commit/41e097a))
  A 6-digit vault value equalled the microsecond fraction of drawer timestamps,
  so the vault-hash pass turned filed_at and last_modified values into
  "...T08:15:06.[redacted vault listed]", which is no longer a timestamp.
  - vault_hashes: a login password or hidden field of 6 to 8 ASCII digits (a
    shorter value is never listed) is listed context-only ("c <hex>"), taken in
    document text only right after a credential cue, and in metadata anywhere
    under a credential-named key.
    Below 9 digits an exact match with an unrelated digit run (a timestamp's
    fraction, a date, a count) is too likely over a whole palace. Card numbers,
    identity numbers, TOTP seeds and note tokens keep their kind at any length.
  - redact: a top-level metadata value that is wholly an ISO 8601 date-time
    (every field in range, under any key that does not name a credential, since
    credential keys are judged before the typed-value rule) or a content_hash
    list of sha256 digests skips only the vault-hash pass; every other pass
    still runs on it. A value with anything more than that shape goes through every pass. The
    content_hash exemption is by key as well as by shape: a listed 64-hex
    value under content_hash is kept (a system-written digest field). So is
    one under source_key, which was kept whole before this change. Under any
    other key it is redacted.
  - A metadata key that names a credential (password, pin, secret, token and
    also passcode, pinCode, otp, totp, cvv, pins, passwords, mypin,
    authorization, bearer) cues its whole
    value, at any depth. The key is judged in linear time at any length.
  - A short digit password in document text is taken after the cues main's
    strong hash took it by: "sshpass -p", "curl -u user:", "login user /", "the
    pin was:", "the password for X is", a separator after the cue word ("->",
    "=>", "-", "|", "(") and "unlock/door/access code"; and before one: "echo
    value | sudo -S", also with options and their arguments before the -S. The
    labels otp, totp, passcode and passwords cue a value in text too. Not
    taken, named: a value with no cue at all, and a value glued to its flag
    ("sshpass -pVALUE").
  - collision_scan: a file whose path was stored redacted under the earlier list
    is mined again after a rebuild, not refused as another file. The row's
    source_key decides; a row without one must fit the path around its
    placeholders.

  *Tests:* 31 new test functions in test_redact_vault_hashes.py, among them test_a_short_digit_password_is_listed_context_only, test_a_value_that_only_looks_typed_still_goes_through_the_pass, test_a_short_digit_password_after_a_command_or_prose_cue_is_redacted and test_a_credential_key_is_judged_before_the_typed_value_rule; 4 in test_collision_scan.py for rows a collection returns unasked or with no metadata
  *Files:* `mempalace/collision_scan.py`, `mempalace/redact.py`, `mempalace/vault_hashes.py`, `tests/test_collision_scan.py`, `tests/test_redact_vault_hashes.py`, `website/reference/python-api/redact.md`, `website/reference/python-api/vault_hashes.md`


- **backfill-age: an interrupt raised while reading the error still gives the fallback line** ([`3882d06`](https://github.com/techempower-org/mempalace/commit/3882d06))
  Follow-up to backfill-age-failure-line-hardening, with no change in
  behaviour. The failure-line formatter catches BaseException, so a
  KeyboardInterrupt or SystemExit raised inside a sqlstate accessor is
  swallowed and the literal fallback line is printed with status 1 (fail
  closed); only an interrupt from the backfill itself is raised again. The
  docstring now says so, and the accessor test is parametrized over a
  non-Exception BaseException, KeyboardInterrupt and SystemExit, catching
  anything that escapes main() so an escaped interrupt fails the test instead
  of stopping the run. The class-name rule now states its bound (a plain
  identifier of at most 64 characters), and the Windows exit status in the
  child-interpreter test is marked as CPython's own behaviour.

  *Tests:* 54 cases in 23 functions (test_backfill_age_dsn.py)
  *Files:* `mempalace/backfill_age.py`, `tests/test_backfill_age_dsn.py`


- **backfill-age failure-line tests cover non-Exception errors, long names, a broken stderr and Windows** ([`6e7cc1c`](https://github.com/techempower-org/mempalace/commit/6e7cc1c))
  Follow-up to backfill-age-dsn-from-env, with no change in behaviour. The
  module docstring now states the SQLSTATE rule exactly (an exact built-in str
  matching [0-9A-Z]{5}) and that an ordinary caught failure returns 1 while a
  KeyboardInterrupt is raised again rather than turned into a status. New tests:
  - a sqlstate accessor raising a BaseException that is not an Exception still
    gives the literal fallback line;
  - a trusted class name of 65 characters gets the generic label, while 64 is
    still named;
  - a stderr whose write fails raises an error with no context or cause, so the
    original exception (and the DSN it quotes) is not carried out;
  - the re-raised KeyboardInterrupt has no context at all.
  The SQLSTATE test now quotes the same fake DSN the backfill receives, so its
  absence check is meaningful. The child-interpreter interrupt case expects the
  platform's own status: -SIGINT on POSIX, STATUS_CONTROL_C_EXIT on Windows.

  *Tests:* 52 cases in 23 functions (test_backfill_age_dsn.py)
  *Files:* `mempalace/backfill_age.py`, `tests/test_backfill_age_dsn.py`


## [2026-12-16]


### Added


- **opt-in KG extraction through a gateway, with hard spend caps, pacing, a kill switch and exclusions** ([`404445d`](https://github.com/techempower-org/mempalace/commit/404445d))
  mempalace-kg-gateway (mempalace/kg_gateway_runner.py) drains the
  extraction queue through a gateway model instead of a local one. It claims
  only rows queued at or after a configured cutoff, newest first. Each drawer
  gets one call with the write-through prompt, its predicate rule closed to
  the 39 canonical relations. Triples go through the local worker's write
  path and carry a new optional edge property, extractor, which is omitted by
  default, so the local worker's Cypher is unchanged. Before every call,
  retries included, the runner checks a kill-switch file, a deadline, a total
  cap and a day cap, then a pacer (at most 50 starts in any 60 s, at most 2
  in flight; both are ceilings). Right before the send the kill switch, the
  deadline, the pacer (confirmed sends only) and the day are checked again: a
  call admitted before local midnight and confirmed after it is admitted
  again, against the new day's cap. A call counts on the day it is
  confirmed: its request's connection setup may cross midnight, so at most
  CONCURRENCY calls can land on the gateway's next day booked on the day
  before (the day cap paces; the total cap and the key budget are the money
  limits). Each call's worst case (prompt bytes as
  tokens plus max_tokens out) is reserved in a SQLite ledger before the call
  is sent and settled from the response's usage. A timeout, a 5xx, or missing or
  incomplete usage keeps the reservation, so the caps hold with calls in flight and
  across restarts. A parse failure is retried once, then the drawer is
  skipped and counted, with nothing written. Each attempt's edges and the
  queue row's completion (conditional on the claim) commit in one
  transaction, so an attempt's edges never commit without its completion
  (a later re-mine can clear the completion while the edges stay). A failed
  triple write (a database error) rolls the attempt back and never completes
  the row: it is held for the claim lease, then claimed again; the third
  failed attempt completes it as gw:write_failed, not remembered, so a
  re-queue extracts again. A value the literal check refuses is dropped and
  counted. A claim lost during the writes rolls them back. A committed rollback
  marks the ledger before its graph delete and a runner refuses to start
  until the ledger clear has finished.
  Exclusions:
  skip wings, a secret judgement, private source paths, secret-pattern hits
  and text that redaction changes. These drawers are never sent; the
  exclusions run again on the row right before each send, the parse retry
  included, and a drawer whose text changed meanwhile is not sent. The key
  comes only from a private file; logs carry fingerprints and counts. Ships
  with a disabled user unit, an example env, --check/--status for a daily
  check, and --rollback-edges (counts only unless --commit) to remove exactly
  the tagged edges. All limits are required config. Output follows
  docs/specs/kg-triple-extraction.md, which this change updates (open
  questions 1, 3 and 4): canonical mapping must be on, only the 39 canonical
  relations are written (a predicate mapping to other is dropped and
  counted), and a re-queued drawer whose text is unchanged is skipped without
  a call.
  The retry count rides on the queue row. A commit whose outcome is unknown
  is read back and settled, and the runner claims nothing until it is; a
  restart needs no record of it (unless a re-mine re-queued it meanwhile,
  the row is done with its edges or unfinished with none from that
  attempt).
  A rollback commit is database-wide: it takes the extractor tag's advisory
  lock exclusive (every runner holds it shared), re-queues the drawers it
  emptied as gw:rolled_back (never skipped as unchanged) and records its time
  per tag, which a runner with another state dir reads at start to forget its
  records. A runner whose lock connection alone is lost is fenced in the
  database: each completing transaction (an extraction, or an unchanged-text
  skip) takes the tag's lock shared for itself and checks the rollback time
  it read at start, so after a rollback it was not stopped for it writes
  nothing and exits 3. A committed rollback reports the edges it deleted, not
  the drawers. A call billed above its reservation stops the runner (exit 3)
  through one latch shared by the workers, checked before every admission
  and send, so no call (a parse retry included) goes out after it, and
  it decides the exit even beside another worker's cap stop or a failed
  release (every row's release is tried), an interrupt after it, an
  unwritable stop record or a failing close. A tag's
  rollback time only moves forward, so the fence never mistakes a new
  rollback for the one a runner read. A stop the unit must not restart
  after replaces a restartable one on the latch, and every stop is latched
  before its ledger settle. The runner claims, and counts as pending, only
  rows with no error or one of its own (gw:), so the local worker's retry
  (which moves queued_at to now) never makes a backlog row claimable.

  *Tests:* 215 (test_kg_gateway_runner.py 210, test_kg_gateway_runner_live.py 5)
  *Files:* `mempalace/kg_gateway_runner.py`, `mempalace/kg_triple_worker.py`, `tests/test_kg_gateway_runner.py`, `tests/test_kg_gateway_runner_live.py`, `deploy/systemd/mempalace-kg-gateway.service`, `deploy/systemd/kg-gateway.env.example`, `docs/kg-gateway-runner.md`, `docs/specs/kg-triple-extraction.md`, `pyproject.toml`


- **--json on every CLI verb; text-only verbs answer it with one JSON envelope** ([`476dd45`](https://github.com/techempower-org/mempalace/commit/476dd45))
  Every leaf verb now takes ``--json`` / ``-j`` (and ``--quiet`` / ``-q``),
  before or after the verb. Before this, 26 leaves under two-level parents
  (``daemon status``, ``rooms list``, ``update check``, ``instructions …``,
  ``kg normalize`` …) rejected the flag, and 17 verbs accepted the global
  copy but printed text anyway (``wake-up``, ``repair-status``, ``mine``,
  ``init``, ``export`` …).

  A verb answers ``--json`` in one of three ways, and every leaf is in
  exactly one set (``_JSON_EXEMPT`` / ``_JSON_ENVELOPE`` in
  ``mempalace/cli/parser.py``; native is the rest):

  - **native**: the handler emits its own JSON document (``status``,
    ``search``, ``drawer get``, ``update configure|check|plan`` …),
    unchanged.
  - **envelope**: the handler prints text only, so ``main()`` captures
    stdout and emits one document instead:
    ``{"command": "rooms list", "ok": true, "exit_code": 0,
    "output": ["…", "…"]}``, plus ``"error"`` when the handler raised.
    stderr is not captured. The process exit code is the handler's. A
    structured payload for one of these verbs replaces its envelope by
    moving it to native.
  - **exempt**: ``hook run`` (the hook protocol's own JSON), ``mcp`` and
    ``serve`` (long-running servers whose stdout is a protocol or a log).

  ``output`` is the verb's own text, line by line, not structured fields:
  the envelope makes every verb's result, success and exit code
  machine-readable, but a script that wants a number from ``wake-up`` or
  ``repair-status`` still parses text. Structured payloads, verb by verb,
  are the follow-up.

  Six enveloped verbs can ask on stdin (``init``, ``sync``, ``purge``,
  ``repair``, ``migrate``, ``migrate-wings``). Under ``--json`` a prompt
  would be invisible and wait forever, so ``input()`` refuses at once: the
  envelope reports ``ok: false``, exit 64 and the question, stdin is not
  read and nothing past the question runs (init's "Mine this directory
  now? [Y/n]" took an empty line as yes). Pass the flag that answers it
  (``--yes``, ``--confirm``, ``--auto-mine``, ``--accept-external-llm``).
  A parser that declares its own long flag (``audit --json``,
  ``logstream list --json``) gains the missing short alias (``-j``, ``-q``)
  unless it uses that letter for something else. The global flag parses
  into its own destination and is joined with the verb's after parsing;
  nothing is read back from ``sys.argv``, so a positional spelled like the
  flag (``split -- --json``, a directory named ``--json``) never switches
  the output format.
  Tracks techempower-org/mempalace#617.

  *Tests:* 163 in tests/test_cli_json_every_verb.py (short aliases where a parser owns the long flag, a positional spelled like the flag, the global flag reaching a verb with its own, update kept native; one per leaf for the flag, one per envelope verb for the document, placement, exit code, exception, native, exempt, no-flag; for prompts, one per prompting verb, a prompt that catches EOFError or Exception, input() restored, no-flag prompts unchanged, the prompting verbs re-derived from every input() in the source, a real init on a temp dir); 3 source-reading dispatch tests now read _main
  *Files:* `mempalace/cli/parser.py`, `tests/test_cli_json_every_verb.py`, `tests/test_cli_palace_exit_codes.py`, `tests/test_cli_pending_drain.py`, `tests/test_cli_window_source.py`


### Fixed


- **backfill-age reads the DSN from MEMPALACE_POSTGRES_DSN, keeping the password out of argv** ([`077e6e8`](https://github.com/techempower-org/mempalace/commit/077e6e8))
  A DSN in argv, password included, can be read by every local user through
  /proc/<pid>/cmdline and ps. main() now takes it from MEMPALACE_POSTGRES_DSN
  when --dsn is not given. An explicit --dsn still wins, even when empty, so a
  blank --dsn is a usage error rather than a silent fall back to the
  environment; a blank or missing DSN echoes nothing. Some driver errors quote
  the connection string (psycopg quotes the password of a URI with a malformed
  percent-escape), so when the backfill fails main() prints one fixed line: the
  class name only for a class that really belongs to builtins, psycopg or
  mempalace (otherwise the label Exception), and a trusted psycopg error's
  SQLSTATE when it is exactly five characters. A literal fallback line is printed
  if building the line fails. It never prints the message, arguments, chained
  causes or traceback, and exits 1; a KeyboardInterrupt is raised again as a new,
  empty one. Not covered: log records from backfill() and the libraries it
  calls, Python warnings, --dsn (the secret is in argv by design), and a
  same-user process reading the environment. The palace daemon's /backfill-age
  route will pass the DSN this way.

  *Tests:* 48 cases in 19 functions (test_backfill_age_dsn.py; 5 run a child interpreter end to end, 2 run the real driver against a closed loopback port)
  *Files:* `mempalace/backfill_age.py`, `tests/test_backfill_age_dsn.py`


### Performance


- **the hallway recompute writes only changed pairs; an unchanged wing writes 0 rows** ([`623f8dc`](https://github.com/techempower-org/mempalace/commit/623f8dc))
  compute_hallways_for_wing runs after every mine that files a drawer, and
  PostgresHallwayStore.replace_wing deleted the wing and re-inserted every
  pair. The largest wing measured holds about 342K pairs, so a mine that
  changed nothing rewrote 342K rows and their index entries. replace_wing
  now reads the wing's stored rows, compares each with the new record
  column by column, and writes only the
  difference in the same single transaction: new pairs are inserted,
  changed pairs are updated and keep their stored created_at, vanished
  pairs are deleted by id, identical pairs are not written. A
  transaction-scoped advisory lock on the wing serializes two recomputes of
  one wing. An empty record list still clears the wing. When the store
  opens the connection, the stored rows stream through a server-side
  cursor, so the client holds the new records plus the difference, never
  the stored rows; a caller's connection uses a plain cursor, and its rows
  may be tuples or dicts (dict_row). Other wings are not written, and
  that is checked: a record of another wing, or a caller's connection in
  autocommit (where the lock would not hold and a failure would leave the
  wing half-written), raises ValueError before any statement; an id
  already stored in another wing raises instead of moving that row, and
  the store's transaction rolls back. Two intended differences from a
  delete and re-insert: a stored pair keeps its created_at, and a stored
  NULL in rooms, dynamics or extra stays NULL where the new value is
  empty. replace_wing
  returns inserted/updated/deleted/unchanged counts. A stopgap: the
  recompute itself still reads every drawer of the wing; an incremental
  update is a separate design.

  *Tests:* 31 (test_hallway_replace_wing_diff.py 31, one for each compared column, four for JSON keys that are not strings, 3 of them live postgres, one checked by xmin, one on a dict_row connection and one for the autocommit refusal and a cross-wing id); test_hallway_store.py 6 updated to the new statement shape and to records of the replaced wing
  *Files:* `mempalace/hallway_store.py`, `tests/test_hallway_replace_wing_diff.py`, `tests/test_hallway_store.py`, `.github/workflows/ci.yml`


## [2026-12-13]


### Changed


- **a re-mine of a growing Claude Code transcript reads only the bytes appended since the last mine** ([`b4f2b3a`](https://github.com/techempower-org/mempalace/commit/b4f2b3a))
  Every mine of a live session re-read its whole .jsonl twice (normalize,
  then authored_at): 30-48 MB/s of reads on familiar for transcripts of
  479 MB and 279 MB (flow row a6cabee8). The Claude Code parse is now a fold
  over lines; mempalace/jsonl_checkpoint.py stores its state at the last
  complete line (one pass for both readers) and the next mine resumes there.
  Contract: append-only sources. The checkpoint is used only for the same
  inode, a file at least as long, a matching fingerprint of sampled bytes
  before the offset, the same parser source and verbatim setting, and a
  record under 30 days old; an edit that keeps inode and length and misses
  every sampled window is not detected (vault_scrub always renames). The
  store: a private 0700 directory reached from / without following links
  through ancestors owned by root or this user and not writable by others
  unless sticky (created with mkdir then fchmod on its fd), 0600
  single-link files, O_EXCL temps synced then renamed, an HMAC over each
  record with a local key, a strict schema and a decompressed-size bound.
  Two locks in one order (an flock on the transcript inode, then a lock
  file in the store) are held by the miner from load to save (which
  re-checks the inode and that the store was not moved) and by vault_scrub
  from dropping the checkpoint to its rename, the drop synced to disk
  (directory fsync) before the rename;
  a drop or sync that fails leaves the transcript unscrubbed and is
  counted. Lock files get the same checks as checkpoints and are never
  deleted. Every mine prunes checkpoints older than 30 days. Drawers are
  those of a full mine: proved by mining a fixture whole vs. at a cut and
  then appended.

  *Tests:* 64 (test_jsonl_checkpoint.py 57, test_vault_scrub.py 7)
  *Files:* `mempalace/jsonl_checkpoint.py`, `mempalace/normalize.py`, `mempalace/convo_miner.py`, `mempalace/vault_scrub.py`, `tests/test_jsonl_checkpoint.py`, `tests/test_vault_scrub.py`


## [2026-12-12]


### Fixed


- **the nightly KG delete sweep reads MEMPALACE_POSTGRES_DSN from the dream's --key-file** ([`49fa2c9`](https://github.com/techempower-org/mempalace/commit/49fa2c9))
  A unit that moved to --key-file (so no secrets file is an EnvironmentFile=)
  lost the Postgres DSN with it: keys.NAMES held only the two API keys, so
  every night logged kg_delete_sweep "skipped: no MEMPALACE_POSTGRES_DSN"
  and the queued orphan Drawer vertices were never removed. The DSN holds
  the database password, so it is read the same way as the keys: only from
  the named 0600 files, only when the environment does not already set it.

  *Tests:* 1 (test_dream_keys.py::test_the_nightly_delete_sweep_gets_its_dsn_from_a_key_file)
  *Files:* `mempalace/dream/keys.py`, `tests/test_dream_keys.py`


## [2026-12-11]


### Added


- **redaction names Canvas LMS access tokens (an id, "~", 64 alphanumerics) in any mix of letters and digits** ([`ccabc47`](https://github.com/techempower-org/mempalace/commit/ccabc47))
  A Canvas token was pasted into a session on 2026-12-11. Its 64-character
  tail was caught only by the generic token shape, which needs upper case,
  lower case and a digit, so a tail of one class would have passed. The new
  canvas kind takes the whole token in any mix, with an id of 1 to 20
  digits, also after a JSON escape or any URL escape (an encoded query or
  quoted value), and leaves 63- or 65-character bodies, an id-less tilde
  string and a token inside a longer word alone. The claude-config guard
  carries the same text.

  *Files:* `mempalace/redact.py`, `tests/test_redact.py`


- **the vault hash list stays current; a report-only diff, a max-age status and a systemd timer every 3 h** ([`cc147d6`](https://github.com/techempower-org/mempalace/commit/cc147d6))
  `build` now syncs the vault CLI first. `diff` fetches the same answer and
  prints counts of what a build would change (exit 0 current, 1 stale, 4
  cannot tell), leaving list and key untouched. `status --max-age HOURS` reads
  the list's age without a vault call. CLI calls take the host's vault lock.
  The user timer runs `diff` every 3 h, or `build` after a drop-in; the daemon
  re-reads a rebuilt list with no reload.

  *Files:* `mempalace/vault_hashes.py`, `deploy/systemd/mempalace-vault-hashes.service`, `deploy/systemd/mempalace-vault-hashes.timer`


### Changed


- **the vault hash list also covers password history, secret-labelled text fields and secrets in notes** ([`c69855a`](https://github.com/techempower-org/mempalace/commit/c69855a))
  Confirmed leaks held values outside the list: rotated passwords, text
  fields named like `api_key` or `security_code`, and tokens in notes.
  `secret_fields` now lists every `passwordHistory` password; a text field
  whose label ends in a secret name; in notes, a `label: value` line under a
  secret label (as written and less edge quotes, which the redactor cuts at)
  and every token-shaped string. Token-shaped is a deliberately partial
  heuristic: 20+ characters, letters and digits mixed, 3+ bits per character,
  not a URL, path, UUID, dotted name or slug; with no system dictionary no
  note token is listed.

  *Tests:* 81 (tests/test_vault_hashes_coverage.py)
  *Files:* `mempalace/vault_hashes.py`, `tests/test_vault_hashes_coverage.py`


### Fixed


- **a DigitalOcean, LiteLLM or base64-blob key right after a literal "%" is redacted again** ([`081a46c`](https://github.com/techempower-org/mempalace/commit/081a46c))
  The URL-escape boundaries added in #686 also excluded a literal `%` before
  these three kinds, so `%sk-do-…`, `%sk-…` and `%ey…` passed in clear. Their
  heads can never sit inside a `%XX` escape, so `%` is a boundary for them
  again; `%XX` escapes and raw `\n`/`\r`/`\t` still are. Canvas, token and hex
  keys, whose first character can be a hex digit, keep `%` excluded.

  *Files:* `mempalace/redact.py`, `tests/test_redact.py`


- **redaction takes private keys in more layouts, and keys after a URL-escaped line break** ([`8add653`](https://github.com/techempower-org/mempalace/commit/8add653))
  A parity run of fake samples against the claude-config secret guard found
  key layouts the guard caught and redaction missed. PEM keys are now taken
  when the body is glued to the header, flattened onto one line with blanks
  (a short last run counts when END or Private-MAC closes it, on the same
  line or the next, so a short word right there goes with the key),
  wrapped at a short width (only when its END line closes it), quoted with
  "> ", followed by prose, or broken by a lone CR; prose right after a
  header is left alone. PuTTY keys are taken when quoted or when the first
  line sits on the Private-Lines line. A URL-escaped key (%0A breaks, %2D
  dashes, %20 or %09 blanks, %2B/%2F/%3D in the body) is taken too. Any URL
  escape before a token now counts as a boundary, as a JSON escape already
  did, and no match starts inside an escape, so a DigitalOcean key or a
  base64 blob after %0A is caught and a git sha after one stays whole.

  *Files:* `mempalace/redact.py`, `tests/test_redact.py`


- **drawer deletes in the AGE graph run as plain SQL under an edge-table lock, never a Cypher DETACH DELETE, and edges a cached-plan writer leaves behind are collected** ([`72afe78`](https://github.com/techempower-org/mempalace/commit/72afe78))
  On AGE PG16 1.6.0 a Cypher DELETE can open a table by a garbage label
  name (apache/age#2588, unfixed on the PG16 branch); the nightly delete
  sweep died on it on 2026-11-16 and stayed paused with about 230,000 ids
  queued. `delete_drawers` now removes the edges (one DELETE on
  `_ag_label_edge`, which every edge label inherits) and the Drawer rows in
  one statement, after locking the edge tables, and records each deleted
  vertex's graphid as a tombstone. A writer running a cached plan can still
  attach an edge to a vertex as it goes, so the sweep first removes edges
  that point at tombstones, retiring a tombstone only once every
  transaction that was open when it was first seen has ended. A 500-id
  batch took 1.5 s on the production graph, against about 16 s per
  statement for the Cypher form.

  *Files:* `mempalace/knowledge_graph_age.py`, `mempalace/kg_delete_queue.py`


## [2026-12-10]


### Added


- **every write is checked against a keyed hash list of the vault's secrets, so a bare password with no shape is redacted** ([`7ad6042`](https://github.com/techempower-org/mempalace/commit/7ad6042))
  A bare password has no shape the pattern passes can match. With
  `"secret_vault_hashes": true`, `redact()` also cuts each text into
  candidate tokens and looks each one up in `<config dir>/vault-hashes`:
  HMAC-SHA256 (16 bytes) under a 32-byte key kept beside it, both 0600 in a
  directory only the user can write. A hit becomes `[redacted vault listed]`,
  with no hash, since the value may be guessable.

  `python -m mempalace.vault_hashes build` writes the list from one vault CLI
  `list items` answer. It prints counts only, replaces the list atomically and
  keeps the old one on any failure (exit 4). A broken or foreign-owned list
  fails closed.

  *Files:* `mempalace/redact.py`, `mempalace/vault_hashes.py`


### Changed


- **a dictionary-word password is listed context-only, redacted only after a credential cue; unhashable field types are skipped** ([`c420851`](https://github.com/techempower-org/mempalace/commit/c420851))
  A 2% drawer sample showed the heavy hitters were login passwords that are
  dictionary words, matching ordinary prose across many wings. Such a value is
  now written `c <hex>` and redacted only right after a credential cue
  (`password=`, `--token `, `ssid: `, URL userinfo). TOTP seeds, card and
  identity numbers are never demoted, and a field's label never demotes a
  value. Malformed item structures are skipped, not fatal.

  *Files:* `mempalace/redact.py`, `mempalace/vault_hashes.py`


## [2026-11-27]


### Changed


- **a mine child takes its redact needles from the writer that spawned it, and the refresher fetches only items whose revision moved** ([`25fb26f`](https://github.com/techempower-org/mempalace/commit/25fb26f))
  Every `mempalace mine` child fetched each configured vault item itself
  (`bw get password`, serially, 30 s limit each). Under a burst of mines one
  fetch took about 8 s and some passed 30 s, so a child with no last good
  value failed closed and filed nothing.

  `needle_seed_fd()` gives a writer the read end of a pipe holding its kept
  values and their fetch times, written in one non-blocking write of at most
  PIPE_BUF (4096 bytes: atomic, so the writer never waits; a larger seed or
  a refused write is no seed); the write end is closed before it returns.
  The writer passes it to one child (`pass_fds`) with the fd number in
  `MEMPALACE_NEEDLE_FD`. At import the child reads it once, closes it and
  drops the variable. No value is ever in an argv, an environment, a file or
  a log. A seeded value counts like one the child's own refresher keeps, so
  the child fetches nothing, and it still fails closed 24 h after the
  writer's fetch. A child without the fd fetches as before; a malformed seed
  is dropped whole.

  `refresh_vault_needles()` reads each configured item's revisionDate from
  the vault CLI's local copy (`data.json`, opened read-only, parsed only
  when its inode, mtime or size changed; no CLI call, no decryption). A JSON
  object hook keeps only `id` and `revisionDate` and drops every other field
  as it is parsed. It fetches an item only when its revision moved since its
  last good fetch (a sync, or an edit on this host), it has no value, or that
  fetch is more than 6 h old. A copy it cannot read, of an unknown shape, or
  missing an id means every item is fetched, as before. It never runs
  `bw sync`. The report adds "unchanged (<age> s)". `bw list items` was
  measured and refused: it returns every item in the vault, decrypted.


## [2026-11-24]


### Changed


- **the source_file lookup index carries id, so a common file's limited read stops walking the primary key** ([`116337a`](https://github.com/techempower-org/mempalace/commit/116337a))
  get() orders every limited read by id, so the per-file probes send
  `metadata->>'source_file' = %s ORDER BY id LIMIT 1000`. For the most
  common source_file values (24k-70k rows each) the planner chose a
  primary-key walk with a filter. It assumed the matches were spread evenly
  through the ids, but they sit together, so the walk read 9-90 % of a
  1.5 M-row table and ran into the statement timeout.

  The source_file lookup index is now `((metadata->>'source_file'), id)`,
  named `<table>_source_file_id_idx`, so a value's matches come out of the
  index already in id order and `LIMIT n` reads n entries. New palaces
  build it at CREATE TABLE. On an existing palace, the single-column
  `<table>_source_file_idx` no longer counts as the lookup index, and
  `mempalace lookup-indexes` builds the new one CONCURRENTLY and runs
  ANALYZE. The old index is left alone: drop it by hand once the new one is
  valid. The parent-id lookup indexes keep one column.


- **redaction takes bcrypt password hashes ($2a$/$2b$/$2y$) as their own strong kind** ([`9929cad`](https://github.com/techempower-org/mempalace/commit/9929cad))
  Caddy basic_auth lines and an app's admin user row put bcrypt hashes into
  14 drawers, and no rule took them: a hash of a person's password can be
  attacked offline. The strong passes now include a `bcrypt` kind: every
  variant (`$2$`, `$2a$`, `$2b$`, `$2x$`, `$2y$`), an ASCII cost of 04-31,
  and 53 characters of salt and digest, with "$" also spelled `%24` or
  `$` and "/" also `\/`. Only a following letter or digit stops a
  match, so a hash that ends a sentence is still taken. The miner masks
  new ones on every write, and the daily secrets check redacts old ones.


- **a slow or locked vault keeps the last good redact needles instead of refusing every write** ([`bdf8f2f`](https://github.com/techempower-org/mempalace/commit/bdf8f2f))
  Vault needles (`secret_vault_items`) were fetched on the write path, and a
  refresh that failed cleared them, so one bw timeout refused every palace
  write until the vault answered again.

  Each item's last good value is now kept in memory. A fetch that fails
  keeps it (logged by label and age, never the value); only an item with no
  good value fails closed, as before, and so does an item whose last good
  fetch is more than 24 h old. A config change still fetches every
  value again. `start_vault_refresher()` runs the fetches on a timer thread
  every half TTL, outside the write lock, and while it runs a write never
  waits on the vault. palace-daemon starts it at startup.
  `refresh_vault_needles()` reports each label as ok, kept, expired or
  none; `vault_status()` gives each label's age.


## [2026-11-23]


### Added


- **The convo miner lists user lines that read as standing rules; `mempalace rules --since` prints them** ([`b0f902e`](https://github.com/techempower-org/mempalace/commit/b0f902e))
  A rule said once in a session ("we should use the good dragon voices") sat
  in the palace verbatim with no memory, no CLAUDE.md line and no hook, and a
  lane in another project broke it (#584). Now every line of the user's
  messages that reads as a standing rule (always / never / every / "we should
  use" / "standing rule" / "from now on" / "I thought we") is appended,
  with the id of the newly filed drawer holding it, to
  `~/.mempalace/rule_candidates/rule-candidates-YYYY-MM-DD.md`
  (`MEMPALACE_RULE_CANDIDATES_DIR`; `MEMPALACE_RULE_CANDIDATES=0` turns it off).
  A line whose words cover an existing memory's `name:` slug
  (`MEMPALACE_RULE_MEMORY_GLOB`, default `~/.claude/projects/*/memory/*.md`) is
  dropped, and a line already listed on an earlier day is not listed again.
  Subagent transcripts and harness-injected turns are skipped, compaction
  summaries and skill or command bodies too: the palace keeps those as before,
  but their record says the harness wrote them. The check runs on
  the user's messages as `normalize.collect_user_messages` gathers them, not on
  the rendered chunk text: the transcript marks only a message's first line with
  `>`, so a rule on its third line would otherwise be missed and an assistant
  blockquote taken for the user's. The flagging never fails a mine.
  The list holds no more than the shared palace does: a line is written as its
  drawer stores it, with secrets redacted, a line with any part in a private
  drawer is not listed, and the files are readable by their owner only, also
  when they or their directory existed with wider modes. A line
  the chunker cut is found in the file's joined chunks, so it is listed under a
  drawer that does hold part of it.
  `mempalace rules --since YYYY-MM-DD` prints the lists.
  The list is a prompt for a review, not a capture of the rules: a rule phrased
  without those words is missed. It is not filtered by wing, so a consumer that
  sends it to a cloud model must apply the knowledge-graph runner's skip wings
  and private path prefixes itself.

  *Tests:* 56 (tests/test_rule_candidates.py)
  *Files:* `mempalace/rule_candidates.py`, `mempalace/normalize.py`, `mempalace/jsonl_checkpoint.py`, `mempalace/convo_miner.py`, `mempalace/cli/parser.py`, `mempalace/cli/cmd_serve.py`, `tests/test_rule_candidates.py`


- **the mine phase file names the step inside a file (lock, reconcile, refresh, write, purge), so a one-transcript mine that waits for hours says where** ([`1a2e44d`](https://github.com/techempower-org/mempalace/commit/1a2e44d))
  The phase file (#548) said `file` for everything between chunking a
  transcript and finishing it: waiting on the per-file lock, reading what
  the palace already holds, the metadata refresh, embedding and writing,
  and the stale-drawer purge. A drain mine is one transcript, so the
  11 h 26 m wait in #548 would still have read only "phase file".

  Each of those steps now reports its own phase with the file counts
  (`file`, `files_total`, `chunks`) carried through, plus `written` /
  `changed` while writing and `orphans` while purging. `lock` is written
  before the blocking flock, so a wait on another holder reads as `lock`,
  not as embedding. The palace-daemon heartbeat prints the phase name
  as-is, so no daemon change is needed.

  *Tests:* 2 new, 1 updated (test_mine_phase: the phase file reads lock with the file counts while the per-file lock is entered; a re-mine of a shrunk file walks lock, reconcile, refresh, purge in order with an orphan count; the walk-order test now expects lock, reconcile and write inside file). Removing the lock, reconcile or purge report each turns one red
  *Files:* `mempalace/convo_miner.py`, `tests/test_mine_phase.py`


### Fixed


- **KG setup waits at most 2 s for the Drawer table before building its unique index** ([`aba2b94`](https://github.com/techempower-org/mempalace/commit/aba2b94))
  When the `drawer_id_unique` index was missing, every KnowledgeGraphAGE
  init issued `CREATE UNIQUE INDEX IF NOT EXISTS` on the Drawer table.
  That takes a SHARE lock, so it waited behind any open write-through
  transaction, and while it waited every later writer queued behind it.
  On familiar (2026-09-28, #556) the daemon's kg_stats init sat there until
  statement_timeout cancelled it: "KnowledgeGraphAGE init failed".

  The build now runs under `SET LOCAL lock_timeout = '2s'`. When the
  lock is not free in time, setup rolls back, logs at info and carries on;
  the next setup tries again. Any other error still raises.

  Checked against Postgres 16 with AGE, a writer holding Drawer and an 8 s
  statement limit: setup failed after 8.0 s before, and now returns in 2.1 s.
  A second writer waited 7.5 s before and 1.5 s now.

  Limits:

  - A setup that gives up on the lock leaves the graph without the unique
    index. If it and the busy writer then write the same drawer id at the
    same time, the graph gets a duplicate Drawer.
  - Once a duplicate exists, the index stays off at every setup until the
    graph is deduplicated. Duplicates can keep growing meanwhile: any two
    overlapping writes of one id add one, with no 2 s wait needed. Setup
    logs a warning each time. No tool deduplicates the graph yet.
  - While the index is missing, every setup counts all Drawer rows and
    their distinct ids first, which reads the whole table.

  The rest of #556 had already landed: the write-through commits once per
  batch (#491) of at most 100 drawers (#644), each drawer's mentions go in
  one UNWIND (#581), and setup skips the index work entirely once the
  index exists (#570, #574).

  *Tests:* test_the_index_build_waits_for_the_drawer_table_only_briefly and test_a_busy_drawer_table_skips_the_index_and_rolls_back fail on the previous code; test_other_index_errors_still_raise keeps every other error loud; test_kg_setup_does_not_wait_for_a_writer_to_build_the_drawer_index holds a real lock (needs AGE)
  *Files:* `mempalace/knowledge_graph_age.py`, `tests/test_knowledge_graph_age_drawer_index.py`, `tests/test_knowledge_graph_age.py`


## [2026-11-21]


### Changed


- **index the judged-parent lookup keys; `mempalace lookup-indexes` builds missing ones online** ([`2423c26`](https://github.com/techempower-org/mempalace/commit/2423c26))
  The search path hides results whose logical parent is judged out. For ids
  it cannot find directly, it runs get(where={key: {"$in": missing}},
  limit=256) for parent_drawer_id and parent_entry_id. Those ids are missing
  by construction, and neither key had an index. So the plan walked the
  primary key over every row until the role's statement_timeout cancelled
  it. On a 1.5 M-drawer palace that was 104 cancellations in 24 h, and a
  search that hit both keys took 64.7 s.

  A new palace now creates both indexes, as it does
  metadata->>'source_file'. An existing palace runs `mempalace
  lookup-indexes`. It works on a side connection with statement_timeout
  lifted for that session, on the table the collection's own statements
  reach. It holds a per-table advisory lock, so two runs never build or drop
  under each other:
  - it builds each missing lookup index with CREATE INDEX CONCURRENTLY and
    marks it as its own (COMMENT ON INDEX with a build id). It drops an
    INVALID index only when it is provably its own: marked by an earlier
    run, or made by this run's CREATE. A failed build is reported by index
    name (exit 1), and the run tries to drop its own INVALID leftover; if
    that fails it marks the leftover for the next run, and the `leftover`
    field says what happened. Any other index under the lookup name,
    including an unmarked one of the same shape, is reported and left
    alone;
  - every run except --dry-run ANALYZEs the table. An expression index has
    no statistics until then, and the planner keeps its default guess and the
    old plan;
  - it EXPLAINs the exact statement the judged-parent lookup sends and
    checks that both its per-value plan and its generic plan use one of the
    key's valid indexes.

  A where-filter on source_file, parent_drawer_id or parent_entry_id now
  names its key literally (metadata->>'parent_drawer_id') instead of binding
  it as a parameter. psycopg prepares a statement after a few runs, and a
  generic plan for metadata->>$1 can't use an expression index on one key.
  A lookup index name longer than PostgreSQL's 63 bytes gets a hash suffix,
  so a long table name can't give two keys the same truncated name.
  On the palace it was measured on, the first search fell from 64.7 s to
  2.3 s.


## [2026-11-17]


### Added


- **a dream run reads its keys from 0600 env files named by --key-file, so a unit needs no EnvironmentFile= on a secrets file** ([`2bd76b0`](https://github.com/techempower-org/mempalace/commit/2bd76b0))
  systemd logs a line of an EnvironmentFile= it cannot parse, in full, so
  a secrets file must never be one. --key-file (repeatable) names an env
  file; the run reads only PALACE_API_KEY and DREAM_LLM_API_KEY from it,
  and only when the environment does not already set them.


- **docs/specs/dream-inbox.md: the dream inbox's format, who may tick a line, and what acted means** ([`0161990`](https://github.com/techempower-org/mempalace/commit/0161990))
  The contract for `scratch/dream-inbox.md` (routed by `nightly --route`,
  #641): the line format, that the dream only appends while a project's lane
  only ticks boxes and the owner decides on the review page, when to tick,
  and that a routed proposal counts as acted once it is decided on the review
  page or no longer proposed after a complete night.

  *Files:* `docs/specs/dream-inbox.md`


- **the nightly dream can route each proposal that names a project to that project's inbox** ([`5831c33`](https://github.com/techempower-org/mempalace/commit/5831c33))
  `python -m mempalace.dream nightly --route` appends one line per proposal
  (lane, proposal id, the first sentence of the ask) to
  `scratch/dream-inbox.md` in each project folder the proposal's sources name,
  under `--projects-root` (a symlinked project counts as its real folder,
  owned by this user; a memory-folder name two folders share names neither).
  A folder is written only when it is outside every git work tree or git
  ignores the inbox path; the write goes through descriptors opened without
  following links, to a 0600 regular single-link file, and an id already in
  the inbox is never appended again. The routing is kept in `judged.json`
  under `_routing` (a reserved key the judge's pruning skips). A routed
  proposal counts as acted once it is decided on the review page, or once a
  night whose producer for its kind ran complete no longer proposes it (a
  night without the judge never closes a contradiction; one that comes back
  is open again). `python -m mempalace.dream routed --out DIR` prints
  `dreams: N proposals routed, M acted` for a lead's daily pass.

  *Tests:* 33 (tests/test_dream_route.py)
  *Files:* `mempalace/dream/route.py`, `mempalace/dream/nightly.py`, `mempalace/dream/__main__.py`, `tests/test_dream_route.py`


### Fixed


- **a re-mine asks which drawers exist by id, never by source_file, and redaction never rewrites a source_file or an id with the broad shapes** ([`42dfd33`](https://github.com/techempower-org/mempalace/commit/42dfd33))
  A transcript's drawers were stored under a source_file the broad token
  shape had rewritten (a project directory segment). A re-mine looked them
  up by the real path, saw none, collided with them on write, and the
  write-error cleanup deleted every one as created by that pass. The
  cleanup now spares every id that existed before the pass, asked by id;
  a failed lookup stops the file. Identity metadata (source_file,
  source_path, drawer_id, id, ids) holding one identifier skips only the broad
  shapes, so a provider key or a named assignment there is still replaced.


- **a DigitalOcean GenAI key (sk-do-) is redacted on every write as its own kind, whatever the case of its body** ([`2b200e4`](https://github.com/techempower-org/mempalace/commit/2b200e4))
  A DigitalOcean GenAI key printed into a session was caught only
  incidentally, by the LiteLLM shape, and named as one; a key whose body
  is letters in one case would have passed. An "sk-do-" token of 20 to
  1000 characters is now its own kind, ahead of the LiteLLM shape.


- **redaction takes PEM private keys (OpenSSH, RSA, EC, DSA, PKCS#8, PGP) and PuTTY private lines** ([`ea2d32d`](https://github.com/techempower-org/mempalace/commit/ea2d32d))
  No built-in rule matched a PEM private key, so a key printed into a session
  reached the palace whole: on 2026-11-17 four distinct OpenSSH private keys sat
  in 24 drawers. The new `pem` kind takes the header, the body (line breaks raw,
  CRLF, or JSON-escaped once or twice) and the END line as one placeholder, and a
  key cut off before its END line too. The header alone, as prose, stays: the rule
  needs 40 base64 characters right after it (80 such mentions in the palace are
  left as they are).

  *Tests:* 47 (tests/test_redact.py: pem, ppk, no-stall)
  *Files:* `mempalace/redact.py`, `tests/test_redact.py`


## [2026-11-15]


### Added


- **default search leaves out drawers flagged judged_class chatter or stale; --all-classes (all_classes=True) returns every drawer** ([`b309a4e`](https://github.com/techempower-org/mempalace/commit/b309a4e))
  docs/designs/judged-drawer-classes.md, condition 2: the search exclusion
  ships, with an include flag and a red test, before the judged-class run
  writes any flag, so a flagged drawer is never unreachable.

  ``search_memories`` leaves out drawers whose stored metadata says
  ``judged_class`` chatter or stale and counts them in ``judged_excluded``,
  with a warning that names the flag; the pool is widened (bounded, three
  rounds) so the page still fills. ``all_classes=True`` (the
  ``mempalace_search`` tool argument, CLI ``mempalace search --all-classes``)
  returns every drawer. ``secret`` is not a search exclusion: those drawers
  are re-redacted instead.

  The filter sits on ``search_memories`` itself, after every candidate source
  (vector, BM25 union, graph, sqlite fallback), and fails open: a hit whose
  stored row cannot be read is kept. The CLI's hub forwarder does not carry the
  flag, so an --all-classes search runs locally; under daemon-strict the flag
  rides on the ``mempalace_search`` tool call. palace-daemon filters its own
  SQL routes in the companion PR.


- **mempalace mine --wait-lock SECONDS — a scheduled mine waits a bounded time for the palace lock instead of failing at once** ([`2c0cdd4`](https://github.com/techempower-org/mempalace/commit/2c0cdd4))
  ``mine_palace_lock`` is non-blocking on purpose: hook-spawned mines must not
  pile up as waiting workers. A scheduled mine that shares the palace with them
  then lost every race (each attempt failed in about a second) and only tried
  again on its unit's restart delay.

  ``--wait-lock SECONDS`` (default 0, unchanged fail-fast) retries on
  ``MineAlreadyRunning`` about every 15 s with jitter until the budget is spent,
  printing one stderr line per wait that names the holder, then fails exactly
  as before (same message, exit 1). It covers the ``--source`` adapter path and
  every ``--mode`` path. The adapter, projects and convos paths lock before
  their first write; session and extract lock per write and re-file the same
  stable ids on retry. Closes #623.


### Fixed


- **LLM and embedding errors never repeat an endpoint's reply or reason, mask the URL, and keep no original exception** ([`51c96db`](https://github.com/techempower-org/mempalace/commit/51c96db))
  A port of upstream 857fbec4 onto the fork's own llm_client and
  embedding modules, hardened in review. An error now names the endpoint
  by a safe label (scheme, host, port and a plain path; never userinfo, a
  query or a fragment, and "the configured endpoint" when the URL does not
  parse cleanly) and describes the failure in fixed words: the HTTP status
  (401 and 403 say "authentication failed"), the exception's type and the
  OS's own words for its errno, or the position of a JSON error. It never repeats the endpoint's reply, its HTTP reason or
  an exception's text, because no pattern reliably finds an arbitrary key
  in untrusted text; an embedding reply with an "error" field is reported
  as having one. Every wrap uses `from None`, and the request is built
  inside the guard, so a bad URL's own text never reaches a traceback.
  Behaviour change: read an endpoint's error message by querying it
  directly.


- **a daemon job whose MCP tool reported isError fails; nested worktree paths collapse to the outer project** ([`f7b742a`](https://github.com/techempower-org/mempalace/commit/f7b742a))
  Two fixes found reviewing the 2026-11-15 upstream picks. A tools/call
  response flagged isError was turned into a successful daemon job when
  its text was not an error dict; it is now a failed job carrying the
  tool's message. And the worktree collapse cut a path at the first marker
  in its list rather than the earliest in the path, so a git worktree
  inside a Claude Code worktree (or the reverse) kept the inner directory
  as the project; it now cuts at the earliest marker by position.


## [2026-11-14]


### Added


- **the dream judge's verdicts are kept in judged.json, so a pair judged once is not judged again and a night with the judge off still reports them** ([`30447c9`](https://github.com/techempower-org/mempalace/commit/30447c9))
  The contradictions pass asked the judge about every pair every night,
  and a night with the local model stopped left all of them waiting, so a
  verdict from an earlier night was lost. Each verdict is now kept in
  judged.json beside the published nights, keyed by the exact rule and
  memory text the judge read, with the model and where it ran. A pair
  found there is answered from it; either text changing asks again; pairs
  the night no longer has are dropped. An unreadable ledger is judged
  afresh. DREAM_LLM_WHERE names a judge reached through a tunnel.


### Fixed


- **an "sk-" key of 20 to 1000 characters holding two of upper case, lower case and digits, such as a LiteLLM virtual key, is redacted on every write, and a bare OpenAI key is redacted to the end of its token** ([`1cbc611`](https://github.com/techempower-org/mempalace/commit/1cbc611))
  A LiteLLM virtual key is "sk-" and 22 random characters, too short for
  the OpenAI shape, so one printed into a session transcript would have
  been stored as is. An "sk-" run of 20 to 1000 characters that stands as
  its own token and holds two of upper case, lower case and digits is now
  replaced with a placeholder. A key of letters in one case still passes,
  and a mixed-case name after "sk-" is replaced. A bare OpenAI key is now
  replaced to the end of its token, where it stopped at the first "_" or
  "-". Anthropic and OpenAI keys keep their own kinds.


- **the nightly dream reads a symlinked memory folder once, reports a stopped judge as off instead of an error, and applies accepted decisions it can apply without judgement** ([`36b5ce3`](https://github.com/techempower-org/mempalace/commit/36b5ce3))
  A project run from two checkouts gets two harness memory folders, and
  one is often a symlink to the other. The inventory read through both, so
  every memory in that project paired with itself at similarity 1.000: 35
  of the 43 near-duplicates in one night were such pairs, and merging one
  would have deleted the only copy. Each real folder is now read once.

  A local judge whose port refuses the connection before the first
  judgement is recorded as judge off, with the pairs waiting for it, and the
  night no longer fails. An accepted decision on a pair that is one file is
  recorded in the applied ledger; every other accepted decision is listed
  with the reason it waits for a lane. A lock keeps two runs from
  overwriting each other's ledgers.


## [2026-11-13]


### Fixed


- **the KG delete sweep only runs DETACH DELETE for ids that still have a vertex, gets its own statement limit, and is bounded by a 30-minute budget** ([`2ffe1d7`](https://github.com/techempower-org/mempalace/commit/2ffe1d7))
  Right after the queued delete-through shipped, the first production
  sweep was cancelled by the database role's 30 s statement timeout: one
  DETACH DELETE took 70-91 s under daytime load. Miners also queued about
  130,000 ids a day, far past the nightly cap of 20 batches.

  Most queued ids never had a vertex (they were filed while write-through
  was paused), so the sweep now asks the `drawer_id_unique` index which ids
  have one (8-29 ms per 500) and runs the batch's DETACH DELETE only for
  those; a batch with none builds no graph connection at all. The graph
  connection carries its own 15-minute statement limit, and the sweep stops
  starting batches after 30 minutes instead of after 20.


- **drawer deletes reach the AGE graph again, even while KG write-through is paused; deleted ids are queued and the nightly dream run removes their vertices in batches (MEMPALACE_KG_DELETETHROUGH, default on)** ([`9a72630`](https://github.com/techempower-org/mempalace/commit/9a72630))
  The delete hook was attached only alongside write-through, and its
  factory was gated on `MEMPALACE_KG_WRITETHROUGH`. Production paused
  write-through on 2026-10-24 for a re-mine drain, so from then on no
  daemon delete reached AGE: each deleted drawer left its Drawer vertex
  and edges behind (#558, measured live 2026-11-13).

  Doing the delete inline is not an option on a large graph: AGE 1.6's
  `DETACH DELETE` measured ~16 s per statement plus ~1 s per vertex on
  production (#610), and the miners delete stale drawers while holding
  the mine lock. So the hook now only inserts the ids into
  `mempalace_kg_delete_queue`, and `python -m mempalace.dream nightly`
  removes the queued vertices in batches of 500 (one statement per
  batch, at most 20 batches a night, each batch's time logged and
  reported in the night's `kg_delete_sweep` step). One sweeper runs at a
  time; ids whose drawer row is visible again wait out a 12-hour settling
  window (the hook runs before the deleting transaction commits) and are
  then acknowledged without touching their live vertex.

  The hook attaches when `MEMPALACE_KG_DELETETHROUGH` is on (the default)
  and a read-only catalog probe finds the graph; a palace without AGE is
  never bootstrapped. `MEMPALACE_KG_DELETETHROUGH=0` opts out.
  Write-through stays its own decision.


## [2026-11-11]


### Added


- **the nightly dream, `python -m mempalace.dream nightly`, runs the inventory and the contradictions pass and publishes one dreams/v1 JSON document with stable proposal ids for a private review page; decided ids are never proposed again** ([`bcb228f`](https://github.com/techempower-org/mempalace/commit/bcb228f))
  Day 3 of the dreaming decision. One document per night (`YYYY-MM-DD.json` and
  `latest.json`, atomic, 0640 in a 0700 folder, pruned after 30 days) carries
  each proposal's stable id (kind, source paths without line numbers, rule lead),
  its first-seen night, and the lane's applied ledger. A review page records
  accept or reject in `decisions.json`, which the writer only reads: a decided id
  is dropped on every later night. The page's limits are enforced by the writer
  (summary 1200 characters, 10 sources, a flat detail of 12 scalars, 2 MB, lowest
  priority kinds cut first). A MemAvailable guard refuses to start under the floor
  and stops the model pass before the next call when the host drops under it.


- **dream day 2, `python -m mempalace.dream contradictions`, asks a local model whether a feedback memory contradicts a CLAUDE.md rule that governs it, on similarity-prefiltered pairs, and proposes only the contradictions** ([`e80fc49`](https://github.com/techempower-org/mempalace/commit/e80fc49))
  Every normative rule and every feedback memory is embedded once through
  palace-daemon `/embed`; each memory is paired with its nearest rules at cosine
  0.55 or more (two per memory, 60 pairs at most, closest first). A rule in the
  global CLAUDE.md governs every project; one in a project's CLAUDE.md only that
  project's memories, matched by Claude Code's project-folder encoding, so a lesson
  saved in one repo is never weighed against another's rules. A local
  OpenAI-compatible model (qwen36-coder by default; URL, model and key from the
  environment) answers contradict / consistent / unrelated with thinking turned off
  (a reasoning model otherwise spent its whole budget and answered nothing). Only
  contradictions become proposals, labelled unreviewed. The first failed judgement
  stops the pass with the error in the stats file; nothing is retried. First real
  run: 60 pairs judged in 134 s, 4 contradictions, all against global rules.


- **dream day 1, `python -m mempalace.dream inventory`, proposes oversized MEMORY.md indexes, CLAUDE.md rules with no named mechanism, and near-duplicate feedback memories, without editing any input** ([`45e4377`](https://github.com/techempower-org/mempalace/commit/45e4377))
  First step of the dreaming decision (docs/superpowers/specs/2026-11-05-dreaming-decision.md):
  read-only checks that need no model. `oversized-index` flags a memory folder's
  MEMORY.md over 200 lines or 25 KB. `no-mechanism` flags a top-level bold-lead rule
  in a CLAUDE.md whose block names no mechanism (a hook, gate, test, timer, script
  or the word itself) and no dated "none yet" line; a bullet that only states a
  fact is not a rule, and `--projects-root` discovery skips git worktrees.
  `near-duplicate` embeds feedback memories through palace-daemon `/embed` (the
  palace's own embedder, nothing loaded locally) and proposes pairs at cosine 0.90
  or more. Every proposal carries its sources and an authority label; the report
  is `YYYY-MM-DD.json` and `.md` in `--out`, which should be private because the
  inputs are. First real run on the fleet: 1 oversized index, 318 rules, 35 pairs,
  17 s, 66 MB RSS.


### Fixed


- **bare JWTs, base64 vault-item blobs, otpauth URIs, one-time codes, PINs, TOTP seeds and Bitwarden notes and secret custom fields are redacted on every write, and a Google client secret of any tail from 24 characters** ([`6b9bb08`](https://github.com/techempower-org/mempalace/commit/6b9bb08))
  The 2026-11-07..09 leak sweeps found secrets that #603's shapes and
  named-assignment pass still let through: Home Assistant long-lived tokens
  printed as bare JWTs, a `bw encode` blob (a whole vault item in base64), a
  Google sign-in code, a registrar support PIN, a vault item's TOTP seed,
  notes and custom fields, and an OAuth client secret with a 29-character tail.
  New shapes: `jwt` (an `eyJ` header, any base64url JSON payload, bounded
  parts), `blob` (base64 JSON from 99 characters, compact or pretty, at the
  start of a run) and `otpauth` (the whole URI). `google` takes any `GOCSPX-`
  tail of 24 or more. One-time codes beside their words ("G-482913 is your
  Google verification code", "Your sign-in code is 482913"), either order,
  any case, have only their digits replaced, with no hash. `totp`/`otp` are
  secret names; a PIN name (`pin`, `pin_code`, `passcode`) takes 4 or more digits,
  grouped or spelled out, the whole run. A Bitwarden custom field's
  value is redacted when a sibling in its own object, in any key order, is a
  secret-ish `name` or a hidden `"type": 1`; `notes` near `"object": "item"`
  (before or after it, so `jq -S` output too). Passes repeat until nothing
  changes; a cascade past 8 fails closed to one distance-free pass. Compact,
  pretty-printed and
  JSONL-escaped JSON are all read.


## [2026-11-07]


### Fixed


- **a value printed beside a secret-ish name (an env dump, a config, a connection URL) is redacted on every write, and Google OAuth client secrets and every Slack token class are built-in shapes** ([`6039e1d`](https://github.com/techempower-org/mempalace/commit/6039e1d))
  Redaction on write (#596) matched provider-prefixed tokens only, so a bare
  database password or `NEXTAUTH_SECRET` printed in an env dump would have
  reached a drawer as written; on 2026-11-07 an OAuth client secret
  (`GOCSPX-…`) and three Slack app tokens (`xapp-…`) already had.
  `_redact_assignments` keeps the name and writes `[redacted assignment]` for
  the value in `KEY=value`, `"key": "value"`, JSON-escaped JSON inside a raw
  JSONL line, JS objects, YAML (block scalars too), `--password=` and a URL's
  userinfo password (to the last `@`, so one holding `@`, `/` or a backslash
  goes whole). Quoted and tight `KEY=value` values are replaced whatever they
  look like unless the whole value is a reference or a mask; loose `key: value`
  needs 8+ characters of two kinds so prose stays readable. Quoted values are
  found by linear scanners and every reference quantifier is bounded, so
  adversarial runs of keys stay linear. `google` now also matches `GOCSPX-`,
  and `slack` matches `xoxe-`, `xoxe.xoxp-` and `xapp-`.


## [2026-11-04]


### Performance


- **a Claude Code transcript is normalized streamed, line by line, and a .jsonl is no longer skipped for being over the 500 MB whole-file cap, so long-running sessions keep reaching the palace** ([`8108ade`](https://github.com/techempower-org/mempalace/commit/8108ade))
  `normalize_conversations` read a transcript whole and split it again,
  about four times the file at peak, so `scan_convos` skipped anything
  over 500 MB. On familiar, jp-eb's 601 MB lead transcript was skipped by
  every mine from 10-31 on, while each mine exited 0. Lcstyle's
  `_try_claude_code_jsonl_lines` (#412) streams the parser over the open
  file, now opened through the same guards as the eager read (no symlinks,
  a FIFO fails instead of hanging, BOM-tolerant). `convo_miner.size_cap_for`
  gives `.jsonl` a 4 GiB runaway bound and every other format keeps
  `MAX_FILE_SIZE`; a non-Claude `.jsonl` over 500 MB still falls through to
  the eager read and is refused there. Measured: the 601 MB transcript
  normalizes at 245 MB peak RSS in 9.5 s, and 13 real transcripts up to
  183 MB produce identical output streamed and eager.


- **the session-manifest mine streams a transcript line by line instead of reading it whole, and no longer loses user messages that carry a raw U+2028, U+2029 or U+0085** ([`625faad`](https://github.com/techempower-org/mempalace/commit/625faad))
  `mine_sessions` read each transcript with `f.read()` and then copied it
  again with `splitlines()`. On familiar a 601 MB live transcript was
  re-mined that way every 30 minutes. The field scan now lives in
  `_session_manifest_fields`, which iterates the open file, so peak memory
  is one line rather than about twice the file. Iterating the file also
  splits only at real newlines: `str.splitlines()` broke at U+2028/U+2029/
  U+0085, which `json.dumps(ensure_ascii=False)` leaves raw inside a string,
  and both halves of such a line failed to parse, dropping that message.


## [2026-10-28]


### Added


- **every backend write replaces credential-shaped text with a placeholder before it is stored, so a token printed in a session transcript never reaches a drawer, shared or private** ([`9e07638`](https://github.com/techempower-org/mempalace/commit/9e07638))
  `BaseCollection.__init_subclass__` wraps each backend's own `add`,
  `upsert` and `update`, so no caller can skip it. Documents and the
  string values of metadata pass through `mempalace.redact`, which turns
  a match into `[redacted <kind> sha256:<first 8 hex>]`. Defaults cover
  Anthropic, OpenAI, GitHub, Slack, AWS access key ids, Google API keys
  and Notion tokens; `secret_patterns` in the palace config adds more,
  whose matches become `[redacted custom]` with no hash, since a
  configured pattern may catch a guessable value. Patterns are shapes, never values. A config that
  cannot be read, or a pattern that does not compile, fails the write.
  An adapter re-run compares the stored drawer against the redacted
  record, so an unchanged document holding a secret is still skipped.


- **an outline source adapter files every published document of an Outline wiki verbatim, one source per document, and an adapter re-run no longer re-embeds a drawer whose content and metadata are unchanged** ([`71a247a`](https://github.com/techempower-org/mempalace/commit/71a247a))
  `mempalace mine <dir> --source outline` reads `outline_url` from the
  palace config and `MEMPALACE_OUTLINE_TOKEN` from the environment, and
  calls only read methods. Every collection is read, or those listed
  under `outline_sources` with their wings. Each published document
  becomes `outline://<team_id>/<document_id>`: a short header plus its
  markdown, verbatim. A document with a sensitive marker is labelled
  `sensitive` as a whole, and each collection is a snapshot scope, so
  deleted, archived or moved documents leave nothing behind.

  `PalaceContext.upsert_drawer` skips a drawer the collection already
  holds with the same content and the same value for every metadata key.
  A full re-extract (Slack, Outline) then embeds only what changed.


## [2026-10-27]


### Added


- **a slack source adapter files the channels listed under slack_sources as one verbatim transcript per channel per day, and core files any record labelled sensitive into the private collection whatever adapter produced it** ([`d568cce`](https://github.com/techempower-org/mempalace/commit/d568cce))
  `mempalace mine <dir> --source slack` reads the channels listed under
  `slack_sources` in the palace config (`channel`, `wing`, and an
  optional `require` pattern a top-level message must match, so a
  direct-message channel can yield one kind of message only). The token
  comes from `MEMPALACE_SLACK_TOKEN`, and only read methods are called.
  Each channel-day becomes `slack://<team>/<channel>/<date>`, with
  thread replies indented under their parent and mentions resolved to
  names. A day with a chunk that matches a sensitive marker is labelled
  `sensitive`.

  `mine_source_adapter` now routes a record labelled `sensitive` from an
  ordinary adapter to the private collection, with a knowledge graph that
  refuses writes, rather than refusing it.


- **the convo miner files transcript chunks that carry a sensitive marker (a private path, a pasted call record, a live transcription) verbatim into the private collection, and moves a shared copy filed before the marker was known** ([`9c719af`](https://github.com/techempower-org/mempalace/commit/9c719af))
  A session that quoted a phone call put the other party's words in the
  shared drawers collection (#588). `mempalace.sensitive` flags a chunk
  that matches a marker, and every chunk that continues its tool output up
  to the next tool call rendered at column 0. `_file_chunks_locked` files
  those verbatim into `mempalace_private_drawers` before the shared purge
  runs, so a shared copy becomes an orphan and is removed, and every
  re-mine classifies the same chunks the same way.

  Defaults are generic. Site-specific names go under `sensitive_markers`
  in the palace config. An unreadable config, an invalid marker, or a
  private-filing failure stops that file's mine with the shared drawers
  untouched. A call id alone is not a marker, because reports link calls
  by id.


- **a livekit-calls source adapter files phone-call transcripts into a private drawers collection that no search, status or wake-up path opens, and any adapter of privacy class sensitive is routed there** ([`eaf20ea`](https://github.com/techempower-org/mempalace/commit/eaf20ea))
  A phone call carries an outside party's words and often benefits or
  health details. RFC 002 §6 defines a `sensitive` privacy class but
  nothing enforced it. Core now files a `sensitive` adapter's drawers in
  `mempalace_private_drawers`, which joins the wrapper-owned collection
  names. Every reader opens the configured drawers collection, so none
  sees the private one unless it is named, and configuring the drawers
  collection as that name is refused. `PalaceContext.upsert_drawer`
  refuses a sensitive record anywhere else. Both mine paths give a
  sensitive adapter a knowledge graph that refuses writes, because the
  graph is shared.

  `livekit-calls` reads `~/.local/share/livekit-voice/calls/*.json` and
  keeps only spoken user/assistant turns. It drops the model-written
  summary, timing metrics and other roles, and keeps the task as
  metadata. It skips records not in a final status, symlinks and
  malformed fields, and never reads under `~/private`. The live palace
  holds 411 drawers from 121 calls in the private collection, and 0 in
  the drawers collection.


### Changed


- **a transcript chunk already in the private collection stays private on every re-mine, so a drawer moved there by hand keeps its place without a marker** ([`791afc5`](https://github.com/techempower-org/mempalace/commit/791afc5))
  Convo drawer ids are positional, so a re-mine plans the same id for
  the same chunk. A relayed phone call carries no marker, so the
  classifier cannot see it and a re-mine filed it back into the shared
  drawers collection (#588). `_file_chunks_locked` now treats any planned
  id the private collection already holds for that source as sensitive.
  A palace with no private collection mines as before; any other failure
  reading it stops the file's mine with the shared drawers untouched.


### Performance


- **a new postgres palace gets an expression index on metadata->>'source_file', and the any-size scoped prefetch is taken only where pg_index shows that index, so a palace without it no longer turns every per-file lookup into a full scan** ([`eb65e60`](https://github.com/techempower-org/mempalace/commit/eb65e60))
  Every per-file lookup compiles to `metadata->>'source_file' = %s`,
  covering the mine's scoped prefetch, `file_already_mined` and the
  purge before a re-file. The metadata GIN serves `@>`, not `->>`, so
  without an expression index each lookup is a sequential scan: about
  24 s on the 1.16M-drawer palace (#567). The production palace has had
  the index since an operator built it CONCURRENTLY on 2026-10-20. No
  code created it, yet `_indexed_scope` treated every postgres
  collection as indexed and kept mines of any size on per-file lookups.

  `_create_table` now builds `{table}_source_file_idx`.
  `PostgresCollection.has_source_file_index()` looks for a valid,
  non-partial btree whose first key is that expression, and caches only
  a True result. When the index is missing it logs one warning per
  table naming the CONCURRENTLY build. `_indexed_scope` requires the
  index, and the convo miner's `SCOPED_PREFETCH_MAX_FILES` gate yields
  to it, so an indexed palace scopes a mine of any size.

  Measured read-only on the live palace (1,261,111 drawers, 2026-10-27):
  60 sampled transcripts took a median of 7.0 ms per `get()` from the
  6th call on, past psycopg's auto-prepare threshold. A scoped
  `prefetch_mined_set` over all 60 took 1.47 s. Before this change, a
  convo mine of more than 10 files took the whole-palace scan, about
  9 min per the #548 measurements.


## [2026-10-25]


### Fixed


- **the KG delete-through deletes again; a Python list now reaches Cypher as a list, so delete_drawers' UNWIND matches its drawers instead of one JSON string, and its count is real** ([`7189e6b`](https://github.com/techempower-org/mempalace/commit/7189e6b))
  `_cypher_literal` rendered every non-scalar through `json.dumps` as a
  quoted string, so `delete_drawers`' `UNWIND $ids` unwound a single
  string and matched no drawer. The delete-through never removed a
  Drawer node or its edges. A probe on a real AGE 1.6 graph confirmed it,
  and production held 93,223 Drawer nodes with no drawer row (of
  1,289,138) on 2026-10-25. `delete_drawers` also ran without
  `fetch=True`, so its count was always 0 and hid the miss.

  Lists and tuples now render as Cypher lists of rendered elements, with
  the dollar-quote check applied per element. Dicts keep their JSON-string
  form. `delete_drawers` is the only caller that passes a list. The
  existing orphans are a separate, reviewed cleanup.


## [2026-10-24]


### Fixed


- **the KG write-through replaces a drawer's MENTIONS edges in three statements instead of CREATE-ing one more edge per mention on every re-file, so a re-mined drawer no longer gains a duplicate set of edges** ([`2b7f7d5`](https://github.com/techempower-org/mempalace/commit/2b7f7d5))
  An incremental re-mine upserts a changed drawer under its old id with
  no delete-through, and `add_mention` always CREATEs, so every re-file
  added a full second set of MENTIONS edges. The chunker-version re-file
  after the 2026-10-24 port (#578) exposed it. 13 of 50 sampled pre-port
  drawers carried duplicated (drawer, entity) pairs, and one live-session
  drawer held 16,872 edges over 36 entities. The per-mention MERGE/CREATE
  was about 90% of that re-file's wall time: 76 drawers/min against
  about 1,050 with the write-through off.

  `KnowledgeGraphAGE.replace_mentions` deletes the drawer's edges with
  one SQL DELETE through `drawer_id_unique` and `idx_mentions_start_id`,
  MERGEs the drawer node on its own, then writes all its current edges
  in one `MATCH … UNWIND` statement (backfill_age's form). That makes
  three statements per drawer whatever its entity count. On the
  production-size graph the Cypher edge delete didn't finish in 120 s,
  and MERGE ahead of the UNWIND took 4.8 s against 0.07 s for MATCH.
  Repeated names collapse to one edge, and an unsanitizable name is
  skipped rather than failing the drawer. Both hooks use it when the KG
  has it, and a drawer whose new content has no entities still loses
  its old edges. A KG without it keeps the per-mention loop.


## [2026-10-21]


### Fixed


- **on postgres a convo re-mine no longer re-stamps every unchanged chunk; completeness is recorded in one source-manifest row per (source_file, extract_mode), written last in the pass, so re-mining an appended live session updates its new chunks plus chunk 0 instead of every chunk** ([`7357095`](https://github.com/techempower-org/mempalace/commit/7357095))
  Every re-mine of a live transcript refreshed each unchanged chunk's
  `source_mtime`/`chunk_total` so the completeness readers would see
  one coherent group (#2183). On postgres, `metadata` is GIN-indexed,
  so each refresh was a non-HOT UPDATE that wrote all eight drawer
  indexes, HNSW included. On the palace host on 2026-10-21 the drainer re-mined
  one 33,443-chunk transcript 45 times in 13 h. In three minutes
  pg_statio showed the HNSW index reading 1.18 GB and the text GINs
  about 1.2 GB, with no seq scans. That was most of the NVMe load, and
  realm.db on the same disk took write holds over 5 s.

  `PostgresCollection` gains a source manifest
  (`<table>_source_manifest`, keyed by source_file and extract_mode)
  with `manifest_get`/`manifest_put`, advertised by
  `supports_source_manifest = True`. With it, the convo miner refreshes
  only chunk 0 (its file-level `content_hash` feeds
  prefetch_content_hashes) and writes the manifest row after every
  upsert of the pass has succeeded. That row is the pass's commit point:
  a pass that fails leaves the previous row, and the file is re-mined.
  `file_already_mined` and `prefetch_mined_set` (full and scoped) prefer
  a current-schema manifest row to the per-drawer groups, and fall back
  to them when there is no row or the read fails. Other backends keep
  the per-chunk refresh unchanged.

  *Tests:* 9 new (test_source_manifest: with a manifest only chunk 0 is refreshed, and nothing without a content hash; without the capability every unchanged drawer is, including a MagicMock collection; manifest reads fail toward the drawer groups; only a current-schema row with an mtime counts; prefetch reads a generator of source files twice). Against real postgres: a re-mine of an appended session updates only chunk 0 and moves the manifest, which both readers see; a pass that fails mid-upsert leaves the manifest stale and the file not mined; without the capability the old refresh runs. Refreshing every unchanged chunk, never writing the manifest, readers ignoring it, or writing it before the upserts each turns tests red
  *Files:* `mempalace/backends/postgres.py`, `mempalace/convo_miner.py`, `mempalace/palace.py`, `tests/test_source_manifest.py`


## [2026-10-20]


### Fixed


- **AGE knowledge-graph setup commits on every path through the Drawer-index check, so its connection no longer sits idle in transaction holding a snapshot after an early return** ([`556d420`](https://github.com/techempower-org/mempalace/commit/556d420))
  `_ensure_drawer_unique_index` committed only on the path that created
  the index. Since #570 the common path returns early because the index
  exists, so every KG setup left its connection "idle in transaction"
  with a snapshot (`backend_xmin` set). On the palace host at 23:51 on
  2026-10-20, this blocked a `CREATE INDEX CONCURRENTLY` in its
  "waiting for old snapshots" phase, and it holds back vacuum's horizon
  for as long as the connection stays idle. The "no Drawer table" return
  had the same leak before #570.

  The checks now run in a helper, and the caller commits once after it,
  whichever way it returns.

  *Tests:* test_every_path_commits_so_setup_never_sits_idle_in_transaction: each of the four paths (no table, index installed, duplicates, index created) commits exactly once. It fails on the previous code
  *Files:* `mempalace/knowledge_graph_age.py`, `tests/test_knowledge_graph_age_drawer_index.py`


- **on postgres, tool_status reuses a result for 60 s, runs one build at a time, and when the count queries miss their timeout it serves the last result (marked stale, for up to 30 min) instead of falling back to the full metadata sweep** ([`63aac38`](https://github.com/techempower-org/mempalace/commit/63aac38))
  Every SessionStart hook calls status. On postgres, status ran three
  whole-table count queries under a 3 s statement timeout, and on a
  miss it fell back to the legacy sweep of every drawer's metadata. On
  the palace host on 2026-10-20 (1.18M drawers, NVMe 89% busy during a
  20,569-chunk mine) the counts kept missing, so each status call added
  a full-table read exactly when the disk was saturated. realm.db, on
  the same NVMe, took a 16.7 s lock hold at 22:41.

  `_tool_status_via_postgres` now caches a successful result for 60 s
  behind a lock. A failed build returns the last result with
  `stale: true` and `stale_age_s`, for up to 30 minutes. Only when no
  result exists at all does it return None, so the caller falls back
  to the sweep as before.

  *Tests:* 6 new (test_tool_status_postgres_cache: a fresh result is reused without querying; a failure serves the last result marked stale; a failure with nothing cached returns None; a result past the stale limit is not served; a cached result is not mutated by callers; tool_status on postgres does not sweep when a stale result exists). A zero TTL (2 failed), no stale serving (3 failed) or returning the cached dict itself (1 failed) each turns tests red
  *Files:* `mempalace/mcp_server.py`, `tests/conftest.py`, `tests/test_tool_status_postgres_cache.py`


- **on postgres, a graph build serves for five minutes even after a write empties the graph cache, so a palace being mined no longer re-runs the room aggregate on nearly every graph_stats call** ([`7eb0dae`](https://github.com/techempower-org/mempalace/commit/7eb0dae))
  After #568, graph_stats on the palace host still ran about 85 times an hour.
  Every mine write calls invalidate_graph_cache(), so nearly every call
  re-ran the room aggregate over 1.18M drawers. Under load it hit the
  30 s statement timeout 12 times in 38 minutes, and the last good
  graph was served instead.

  On postgres, the last graph a build produced now serves for
  `_GRAPH_PG_SERVE_RECENT_S` (300 s) whatever the invalidation, and
  only then is the aggregate run again. A room created by a mine shows
  up in graph_stats, traverse and tunnels at most five minutes late. The
  60 s cache and its write invalidation are unchanged for the other
  backends.

  *Tests:* 2 new in test_palace_graph_single_flight: five writes inside the window run the aggregate once; after the window a write rebuilds. A zero window, or never stamping the build time, each turns a test red
  *Files:* `mempalace/palace_graph.py`, `tests/conftest.py`, `tests/test_palace_graph_single_flight.py`


- **a Claude Code transcript's tool output that isn't text (a binary piped to stdout, or a minified-code line) is replaced by a marker giving its size before it is filed, so it no longer becomes drawers that recall surfaces as "essential story"** ([`990d331`](https://github.com/techempower-org/mempalace/commit/990d331))
  jp-92's post-compaction recovery block on 2026-10-20 pulled drawers
  from wing plan_realm_watch that were binary garbage: UTF-16 and
  U+FFFD fragments from a binary dumped through Bash, and minified JS
  from a bundled CLI. `_format_tool_result` passed tool output through
  as-is, so every 800-character chunk of it became a drawer.

  Before formatting, a tool result whose printable share is under 85%
  becomes `[binary output omitted: N chars]`. Each line of 1,000+
  characters with under 5% whitespace and at least 10% `;{}()=`
  becomes `[minified code line omitted: N chars]`. The neighbouring
  lines are kept. This applies in verbatim mode too: it is nobody's
  words, and the marker keeps its size. JSON, CSS and prose sit below
  the punctuation floor and are kept. Run over the 2,941 drawers in
  plan_realm_watch, the same rules flag 8 binary and 13 minified-code
  drawers, and no JSON, prose or ordinary code.

  *Tests:* 6 new (test_normalize_non_text: UTF-16 and U+FFFD output are omitted; a minified line is omitted and its neighbours kept; JSON, CSS, prose and a stray U+FFFD are kept; verbatim mode omits too; Bash output keeps its other lines). Not calling the filter (2 failed), dropping the punctuation floor (1 failed) or switching off the binary rule (3 failed) each turns tests red
  *Files:* `mempalace/normalize.py`, `tests/test_normalize_non_text.py`


- **AGE knowledge-graph setup no longer counts duplicate Drawer ids when the drawer_id_unique index is already installed, so opening the graph stops running a COUNT(DISTINCT) over every Drawer row** ([`c643e0b`](https://github.com/techempower-org/mempalace/commit/c643e0b))
  `_ensure_drawer_unique_index` ran on every KG setup. Before checking
  whether the index existed, it counted duplicate ids with
  `COUNT(*) - COUNT(DISTINCT (properties::text)::jsonb->>'id')` over the
  whole Drawer label table: 1.2M rows and 401 MB on the palace host on
  2026-10-20, where the index had long been installed. jp-92 saw that
  statement among the active queries while the palace host sat at load 48.
  Setup now looks up `drawer_id_unique` in `pg_indexes` first, and
  returns when it's there. A missing index is still created only when
  the table has no duplicates.

  *Tests:* 4 new (test_knowledge_graph_age_drawer_index: an installed index skips the duplicate count and the CREATE; a missing index is created when there are no duplicates; duplicates still block it; no Drawer table does nothing). Removing the early return turns tests red
  *Files:* `mempalace/knowledge_graph_age.py`, `tests/test_knowledge_graph_age_drawer_index.py`


- **on the postgres backend a paged get() that continues the previous page of the same filter reads `id > <last id>` instead of OFFSET, and a read that doesn't ask for documents no longer fetches them, so a full walk over the drawers table is linear in pages rather than quadratic** ([`dba9212`](https://github.com/techempower-org/mempalace/commit/dba9212))
  OFFSET re-walks every earlier row, so `get(limit=, offset=)` loops
  were O(n^2) in pages. On the palace host on 2026-10-20 (1.18M drawers, load
  49), three of them ran over the whole table: the miner's prefetch
  (scoped by #566), the graph fallback (removed by #568) and
  `compute_hallways_for_wing`, which pages every drawer and keeps one
  wing client-side. The exporter, repair, migrate and closets use the
  same loop.

  PostgresCollection remembers, per filter, the offset where its last
  page ended and the last id it returned. A page that starts there
  appends `id > %s` and drops the OFFSET. The row after the first k
  rows in id order is the first row whose id is greater than the last
  of them, so the page is the same. Under concurrent writes it is the
  better answer, since no row is skipped or repeated because an
  earlier one moved. Any other offset uses OFFSET as before. The memo
  holds 256 entries, and an entry expires after 120 s. A metadata-only
  read now selects `NULL::text` in the document slot: detoasting the
  document was most of the bytes each page read.

  The compiled filter is now parenthesised before it is ANDed with
  another clause. A top-level `$or` compiles to `(a) OR (b)`, so
  `... AND id > %s` bound as `(a) OR ((b) AND id > ...)` and a keyset
  walk never ended. The same precedence was already wrong on main in
  `delete(ids=..., where={"$or": ...})`, which bound as
  `id IN (...) AND (a) OR (b)` and deleted every row matching `b`.

  *Tests:* 17 new or kept fake-connection tests in test_postgres_keyset_paging: a walk continues by keyset; a filtered walk keeps its filter; an unreached offset, another filter or an expired entry uses OFFSET; the memo is bounded; an empty page writes nothing; an id lookup never uses it; the document is selected only when asked for; a $or filter is parenthesised before the keyset clause. Plus a real-postgres walk (TEST_POSTGRES_DSN) that matches the full id order with and without a filter, documents included, a $or walk ends, and delete(ids=, where=$or) removes only the intersection. Never resuming, remembering the wrong next offset, always selecting the document, never expiring an entry, or dropping the parentheses each turns tests red
  *Files:* `mempalace/backends/postgres.py`, `tests/test_postgres_keyset_paging.py`


- **on postgres, build_graph runs one aggregate at a time and never falls back to a row walk when the aggregate fails; it serves the last good graph instead, or raises GraphUnavailableError when there is none, so a statement timeout under load no longer turns every graph_stats call into an OFFSET walk over every drawer** ([`9a12d49`](https://github.com/techempower-org/mempalace/commit/9a12d49))
  On the palace host on 2026-10-20 (load 49, 16.8 GB swap) graph_stats ran
  with up to 8 calls in flight, because every SessionStart hook calls
  status and every mine write empties the 60 s graph cache. Each call
  ran its own room aggregate. Under that load the aggregate hit the
  statement timeout (13 times in 3 h), and every failure fell back to
  the chroma-style walk: `col.get(limit=1000, offset=...)` over all
  1.18M drawers, which re-reads the primary key from the start on every
  page. The fallback ran exactly when the database was already
  saturated.

  Now postgres builds run behind one lock, and a caller that waited
  reads the build it waited for. A failed aggregate returns the last
  good graph, which a write's invalidate_graph_cache() keeps, or raises
  GraphUnavailableError when no graph was ever built. For 30 s after a
  failure, callers get the same answer without retrying. An unavailable
  fast path (no psycopg2, no dsn) still walks, as before.

  *Tests:* 6 new (test_palace_graph_single_flight: a failure with no earlier graph raises and never walks; a failure after a write serves the last good graph; a recent failure is not retried by the next caller; a retry happens after the window; 8 concurrent callers share one aggregate; an unavailable fast path still walks), and test_build_graph_falls_back_to_walk_on_postgres_failure became test_build_graph_does_not_walk_on_postgres_failure. Restoring the walk on failure (5 failed), removing the build lock (1 failed) or removing the retry window (1 failed) each turns tests red
  *Files:* `mempalace/palace_graph.py`, `tests/conftest.py`, `tests/test_palace_graph.py`, `tests/test_palace_graph_single_flight.py`


## [2026-10-15]


### Fixed


- **a convo mine of at most ten files reads only its own files' and wing's drawers before mining, instead of two scans of every drawer in the palace, so a one-file drain mine in the `money` wing spends 84 s in prefetch rather than two scans of 1.16M drawers** ([`c19726e`](https://github.com/techempower-org/mempalace/commit/c19726e))
  Before deciding what to mine, the convo miner ran two whole-palace
  scans, `prefetch_mined_set` and `prefetch_content_hashes`, paging
  through every drawer in every wing. That suits a thousand-file sweep,
  but a palace-daemon drain mine is one transcript, and on the
  1.16M-drawer postgres palace it cost the same: the mine phase file
  (#548) showed one-file mines in `prefetch` for 5 to 10 minutes, and
  the content-hash scan alone measured 557 s.

  For a target of at most `SCOPED_PREFETCH_MAX_FILES` (10) files, the
  mined set is built from one `source_file` lookup per file and the
  content-hash map from one lookup of the target wing. Both page,
  folding one page at a time, so memory holds a page however big the
  scope. Measured on the live palace, read-only, for a one-file mine:
  the mined set took 26 s, and the content hashes 58 s for the `money`
  wing and 414 s for `2g` (217K drawers), peaking at 186 MB against
  the full scan's 204 MB. An unpaged `get_all_metadata` fetch of `2g`
  peaked at 820 MB, which is why it is not used.

  The results are exactly the full scan's, restricted to the scope:
  the completeness (`chunk_total`), schema-version and extract-mode
  rules are the same code, and every content-hash key is
  `(wing, hash)`, so no other wing's drawer could ever match. On
  postgres a `source_file` lookup is a sequential scan (about 24 s;
  `metadata->>'source_file'` has no index), which is why the threshold
  is ten files rather than more. Larger mines keep the single scan. The
  `prefetch` phase record now carries `scoped`.

  *Tests:* 29 new (test_scoped_prefetch: the scoped mined set equals the full scan restricted to the files, across four scopes and three extract modes; the completeness rule holds; the scoped hash map equals the full scan for the wing, across three wings and three modes, splitting comma-joined hashes; neither scoped path issues an unfiltered or unpaged read, and repeated paths are looked up once; pages hold one page at a time; the unscoped path still scans; a small mine passes its files and wing, a mine over the threshold passes neither; a scoped re-mine skips both files and adds no drawers). Keying the file lookup by wing, never taking the scoped path, dropping the de-duplication of repeated paths, replacing the wing scope with a full read, filtering the wing lookup by the wrong field, or stopping after the first page each turns tests red
  *Files:* `mempalace/palace.py`, `mempalace/convo_miner.py`, `tests/test_scoped_prefetch.py`


## [2026-10-14]


### Added


- **a convo mine reports its current phase and counts to the file named by MEMPALACE_MINE_PHASE_FILE, so a spawner can see where a slow or idle mine is spending its time** ([`70c78e0`](https://github.com/techempower-org/mempalace/commit/70c78e0))
  A drainer-spawned transcript mine once waited 11 h 26 m at ~0 % CPU
  and left no line in any log (#548). Its stdout and stderr are piped
  and read only at exit, and the daemon's own heartbeat (palace-daemon
  #304) can show that a mine is idle but not where.

  With `MEMPALACE_MINE_PHASE_FILE` set, the convo mine rewrites that file
  atomically with `{phase, since, updated, pid, ...counts}` as it moves
  through open, prefetch, then per file normalize, chunk and file (embed
  and write), then hallways, validate and done. Writes within one phase
  are throttled to one per 2 s; a phase change always writes. The tmp
  file is opened O_EXCL|O_NOFOLLOW, so a link planted at its name is never
  written through. Unset, it is a no-op, and a write failure never breaks
  the mine. Only convo mines are instrumented; a project mine leaves the
  file absent. The daemon side
  that sets the variable and reads the file is a follow-up palace-daemon
  change.

  *Tests:* 6 new (test_mine_phase: unset is a no-op; the record carries phase, pid and counts; same-phase throttling and phase-change writes; an unwritable path never raises; a link planted at the tmp name is not written through; a real convo mine walks all eight phases in order). Removing the file-phase report, the since reset, the throttle, the error swallow, or the O_EXCL|O_NOFOLLOW open each turns one red
  *Files:* `mempalace/mine_phase.py`, `mempalace/convo_miner.py`, `tests/test_mine_phase.py`


## [2026-10-13]


### Fixed


- **the auto-query classifier honours an optional MEMPALACE_AQ_DEADLINE, capping every daemon call to the time left and skipping calls with none, so a slow palace degrades to a receipt instead of a hook kill** ([`b53bd60`](https://github.com/techempower-org/mempalace/commit/b53bd60))
  The palace-auto-query hook kills the classifier at a 4 s budget, but the
  classifier allowed its daemon calls 2 s (wings) + 2 s (fast route) + 8 s
  (hybrid /mcp). A hybrid search slower than about 3.5 s was killed
  mid-call, leaving no result and no receipt naming the slow call. That was
  the residual "palace slow" fire, measured on 2026-10-12 at light load.

  With `MEMPALACE_AQ_DEADLINE` (epoch seconds) set, `deadline_timeout()`
  caps each call to the time left minus a 0.3 s margin and skips any call
  with less than 0.2 s left. The classifier then returns its normal degraded
  receipt. With the variable unset, every timeout is unchanged. The hook
  starts exporting the variable in a follow-up claude-config change.

  *Tests:* 13 new (test_auto_query_deadline: deadline_timeout unit cases; each of the wings, fast and mcp calls capped and skipped; the real classifier against a hanging daemon finishes by a 2 s deadline with an error receipt, plus a positive control that without the deadline it outlives a 4 s budget). Making deadline_timeout ignore the variable turns 9 of the 13 red
  *Files:* `mempalace/auto_query/runner.py`, `mempalace/auto_query/__main__.py`, `tests/test_auto_query_deadline.py`


## [2026-10-09]


### Fixed


- **the "no curated document in the top N" banner names the depth the search actually examined (30 after a deep fetch) instead of the limit, and JSON carries it as depth_examined** ([`9078c99`](https://github.com/techempower-org/mempalace/commit/9078c99))
  After #534's conditional deep fetch, a `--limit 3` search with nothing
  curated in its first three hits re-asks for 30, finds nothing curated there
  either, then truncates back to 3. The banner read ``len(results)`` after
  that truncation, so it said "no curated document in the top 3" when the
  true and stronger statement was "in the top 30". Observed live on
  2026-09-19 on the `2g` wing.

  Both routes (bm25-fast and hybrid) now record ``depth_examined``, the
  number of distinct hits checked before truncation, and the banner uses
  it. Results that never carry the field, from older daemons or other
  callers, keep the old wording.

  *Tests:* 7 new (test_search_depth_examined: JSON depth after a deep fetch, banner wording, shallow depth without a deep fetch, each on both routes; banner fallback without the field). 6 of 7 red on the old code; dropping the field from the hybrid site alone turns exactly its 3 cases red
  *Files:* `mempalace/cli.py`, `tests/test_search_depth_examined.py`


## [2026-10-04]


### Fixed


- **a wing-scoped search on postgres counts its scope in one statement instead of reading every drawer, so a 57K-drawer wing searches in 0.08 s (was 7 s) and the 217K-drawer 2g wing in 0.13 s (was 69 s)** ([`b6ff33f`](https://github.com/techempower-org/mempalace/commit/b6ff33f))
  Every scoped search reports ``available_in_scope``. ``_count_in_scope``
  computed it by paging ``get(include=[])`` 5,000 ids at a time, because
  ChromaDB's ``count()`` takes no ``where``. On postgres that read the whole
  scope, and ``include=[]`` still decoded every row's metadata. Profiled on the
  production palace, one ``wing="memorypalace"`` search spent 6.93 s of 7.0 s
  there: 12 pages, 57,063 rows. The search itself took about 0.1 s. That was
  the whole "palace slow (>4s)" timeout on the auto-query hook, about 9 % of
  its fires on 2026-10-03/04.

  Collections gain an optional ``count_where(where)``. The ``BaseCollection``
  default returns ``None``, meaning "can't, page instead", so ChromaDB and the
  other backends keep the old count unchanged. Postgres implements it as one
  ``SELECT COUNT(*) … WHERE`` through ``_where_to_sql``, the translation
  ``get()`` uses, so the two cannot disagree. ``EmbeddingCollection`` forwards
  it explicitly, because the base default shadows ``__getattr__``, the same
  trap as ``facet_counts`` and ``get_all_metadata``. The searcher trusts only a
  non-negative int and pages on anything else.

  Measured against the production palace with the same query, 3 runs each,
  before → after, with ``available_in_scope`` identical:

  - wing ``memorypalace``: 5.7–7.0 s → 0.08 s (57,036)
  - wing ``2g``: 68–70 s → 0.13 s (216,535)
  - unscoped: 0.17–0.27 s → 0.17–0.19 s (unchanged)

  *Tests:* 13 new (test_searcher_scope_count: count_where used and get never paged; None, missing, raising or non-int answers fall back to paging; unfiltered keeps count(); base default is None; the wrapper forwards; plus test_postgres_count_where_matches_a_paged_walk against real postgres for wing, $and, $or, $in, $ne, empty and unfiltered scopes). Perturbations, each red on its own test: wrapper forwarder removed, searcher ignores count_where, postgres count drops its WHERE
  *Files:* `mempalace/backends/base.py`, `mempalace/backends/postgres.py`, `mempalace/backends/embedding_wrapper.py`, `mempalace/searcher.py`, `tests/test_searcher_scope_count.py`, `tests/test_backends_postgres.py`


## [2026-10-03]


### Fixed


- **the Claude Code plugin's MCP server runs the shipped mempalace-mcp console script again, so palace search works on any host instead of only where a hand-built venv exists** ([`5558069`](https://github.com/techempower-org/mempalace/commit/5558069))
  ``.claude-plugin/.mcp.json`` had drifted from upstream to
  ``${CLAUDE_PLUGIN_ROOT}/venv/bin/python …/palace-daemon/clients/mempalace-mcp.py
  --daemon http://<palace-host>:8085``. That venv is never committed and never synced
  between hosts, so wherever nobody had built it by hand the server failed to
  start. ``claude mcp list`` on the palace host reported ``Failed to connect``
  with ``ENOENT … posix_spawn 'stdio'``. Every Claude Code session outside the
  memorypalace project then had no palace search, because only that project's
  own ``.mcp.json`` supplied a working server.

  The file is restored byte-for-byte to upstream's form,
  ``{"mempalace": {"command": "mempalace-mcp"}}``. That is the console script
  every install provides, and it already reads the daemon URL and key from the
  user's environment. It now agrees with ``.claude-plugin/plugin.json`` and the
  project ``.mcp.json``, which both already said ``mempalace-mcp``. It also drops
  a hard-coded host and a home-directory path from a shipped manifest.

  Verified: an MCP handshake with ``mempalace-mcp`` from a neutral directory
  returns ``search-only`` with the single ``mempalace_search`` tool.

  *Tests:* 4 new (test_claude_plugin_mcp_config: valid JSON with a mempalace server; command is a [project.scripts] entry point; no host-specific paths or daemon URL; the three declarations agree), 3 of them red on the old config
  *Files:* `.claude-plugin/.mcp.json`, `tests/test_claude_plugin_mcp_config.py`


## [2026-09-27]


### Fixed


- **the postgres hallway store streams a full pass through a server-side cursor, so the entity-tunnel rebuild stops timing out on 2.6M rows** ([`05b4974`](https://github.com/techempower-org/mempalace/commit/05b4974))
  ``iter_hallways()`` feeds the entity-tunnel step of every derived-graph
  rebuild (a projects-mode mine with tunnels, ``mempalace tunnels
  --rebuild``). On the postgres store it fell back to ``list()``, which sorts
  every row by co-occurrence and fetches them all at once. After the palace
  host's #479 cutover that is 2,596,487 rows. Measured read-only, it was
  cancelled by the statement timeout, so every entity-tunnel rebuild failed.
  Without the timeout it would hold the whole table in memory, the #551 cliff
  again on the new store.

  ``PostgresHallwayStore.iter()`` uses a named server-side cursor
  (``itersize`` 2000, no ORDER BY). One cursor reads one snapshot, so every
  row comes back exactly once, which separate OFFSET pages do not guarantee
  (#553). The same prod probe now streams all 2,596,487 rows in 45 s at 93 MB
  RSS under a 2G cap. A missing table yields nothing, with one warning, the
  same as the other reads.

  Also restores RST quoting in three #552 docstrings, and the ``miner``
  entity-tunnel docstring now names ``iter_hallways``.

  *Tests:* 3 new (test_pg_hallway_iter: named cursor + itersize + no ORDER BY + transaction closed; missing table warns once; iter_hallways on postgres never calls list()), all red on the old code
  *Files:* `mempalace/hallway_store.py`, `mempalace/hallways.py`, `mempalace/miner.py`


- **postgres get(limit, offset) pages in primary-key order, so offset walks stop missing 27-31% of a wing and duplicating about half** ([`fe5516b`](https://github.com/techempower-org/mempalace/commit/fe5516b))
  ``PostgresCollection.get`` emitted ``LIMIT/OFFSET`` with no ``ORDER BY``.
  Postgres promises no row order without one. With ``synchronize_seqscans``
  (the default) and concurrent writes, successive pages start from different
  scan positions. Measured read-only on the palace host's 997,109-row
  ``mempalace_drawers``, the ``compute_hallways_for_wing`` walk saw 6,472 and
  then 6,131 distinct drawers of the money wing's 8,916, with 4,360 and 5,639
  duplicates. Every offset-paged walk was affected: hallways, which shrank
  and wobbled from 32,299 to 11,459 in one recompute; export; repair;
  migrate; closets; the palace graph.

  A paged ``get()`` now adds ``ORDER BY id``. ``id`` is the primary key, so
  the read is index-ordered. The same walk sees 8,916 of 8,916 with 0
  duplicates, twice. It takes 66 s against 35 s for the full 997K-row walk.
  An unpaged ``get()`` keeps its unordered, cheaper plan. Keyset pagination
  would be faster but changes the ``get(offset=)`` contract, so it is left
  as a follow-up.

  *Tests:* 6 new (test_postgres_get_paging_order: paged get renders ORDER BY id before LIMIT/OFFSET for 4 shapes; unpaged get stays unordered; real-postgres offset walk over rows whose heap order differs from id order returns every id once, sorted). 5 red on the old code.
  *Files:* `mempalace/backends/postgres.py`


- **the JSON hallway store streams, so a mine no longer reaches 8 GB and gets OOM-killed on a 1.56 GB hallways.json** ([`55811d1`](https://github.com/techempower-org/mempalace/commit/55811d1))
  palace-daemon on the palace host was memcg-OOM-killed every 10-45 minutes
  at about 8.2 GB anon-rss (#551). The cause was not the transcript. A 35.9 MB
  transcript mines at 959 MB into a throwaway palace with no hallways. The
  cause was ``hallways.json``: 1,561,218,945 B and 2,596,749 records, still on
  the JSON backend because the #479 postgres cutover had not been run. Every
  convo mine that files a drawer runs ``compute_hallways_for_wing``. The JSON
  store called ``json.load`` on the whole file for the dynamics lookup, again
  for ``replace_wing``, and then rewrote the file from one list. A bare
  ``json.load`` of that file is killed at 8,368,656 kB under an 8G cap. The
  same mine with a copy of the production file is killed at 8,367,512 kB,
  which is the production signature.

  ``JsonHallwayStore`` now streams every operation through
  ``migrate_hallways.iter_hallway_records``. ``_save_hallways`` writes from
  any iterable, byte-identical to ``json.dump(indent=2)``. ``replace_wing``
  passes the other wings straight from the old file into the temp file. The
  same mine now peaks at 978,068 kB max RSS. All 2,596,749 other-wing records
  come out identical, checked record by record.

  Two behaviour changes. ``replace_wing`` refuses to overwrite a truncated or
  malformed file. The old code read one as ``[]`` and replaced it with the
  single wing, silently dropping every other wing. Also, a ``delete`` with no
  match no longer rewrites the file. The projects-mode entity-tunnel step now
  streams through a new ``iter_hallways()`` instead of ``list_hallways()``,
  which lists every record.

  The file is still rewritten in full on each write, which is O(palace) I/O.
  The #479 postgres store stays the real end state for large palaces. This
  change removes the memory cliff for installs that stay on JSON.

  *Tests:* 7 new (test_hallways_json_streaming: subprocess peak-RSS gate over 200K records, red on the whole-file store with +235 MB and green with +0; byte-identical save; truncated file survives replace_wing; no-match delete does not rewrite; list offset/limit parity; iter_hallways stops at truncation; the entity-tunnel step never calls list_hallways)
  *Files:* `mempalace/hallways.py`, `mempalace/hallway_store.py`, `mempalace/miner.py`


## [2026-09-18]


### Added


- **`mempalace reconcile-docs` queues a mine for every curated doc the palace missed** ([`fdd0d7f`](https://github.com/techempower-org/mempalace/commit/fdd0d7f))
  The curated-docs re-index hook (`palace-memory-sync.sh`) is a listener,
  and a listener covers only the writes that reach it. Measured on the live
  hook before any code: a doc written in a lane worktree (its Bash matcher
  `/Projects/[^ /]+/…` excludes the path; its shell-glob matcher MATCHES it
  and the mine then dies on the palace host, which has no
  `.claude/worktrees` at all), a doc landing by merge or `git pull` (no
  tool event), a glob token taken for a filename, a path a command merely
  mentioned. `docs/specs/` had 0 drawers for 7 files (#528).

  `mempalace reconcile-docs <repo-root> [--wing W] [--dry-run] [--force]
  [--json]` does not listen. It enumerates `CLAUDE.md` + `docs/**/*.md`,
  asks the palace what it recorded (`mempalace_mined`, `max_source_mtime`)
  and queues a background single-file projects-mode mine for every doc that
  is stale or absent — the payload `palace-doc-sync.sh` sends, through the
  same poster, now **byte-identical** (`_post_daemon_mine_cli` writes
  compact separators). Undecidable files (no recorded mtime) are reported
  and never queued. Reports `queued / current / undecidable /
  skipped-ignored` in files.

  **Producer/consumer pair:** the hook's path matcher and this verb's
  enumeration must agree on what a curated doc is; `tests/
  test_curated_pattern_agreement.py` runs both (the hook's regex, its
  `case` glob via bash, the enumerator on a built tree) and pins their one
  known disagreement — worktree paths — as a hook defect that the dotfiles repo
  guards with an early exit (its commit d0fa9d6). The wing is the hook's
  `basename | tr 'A-Z-' 'a-z_'`, executed for real in the test.

  Two refusals at exit 2: a linked-worktree root (the message names the main
  checkout) and an empty palace answer for the wing — a wrong `--wing`
  would queue the whole repo, and each single-file curated mine pays a
  ~20-minute derived-graph recompute (#474). `--force` overrides.

  Found on the way: `_doc_is_gitignored` appended the `None` a directory
  without `.gitignore` yields and swallowed the resulting AttributeError,
  so every doc read "not ignored"; and under `--json` the poster's per-file
  receipts landed in front of the document. Both fixed and pinned.

  **Planning note for the first real pass:** `--dry-run` on
  `~/Projects/memorypalace` reported **71 files would queue** (the palace
  held 603 sources for the wing, only 2 of them curated docs). At ~20 min
  per mine that is roughly a day of derived-graph work if run unpaused; the
  lead runs the first pass.

  *Tests:* tests/test_cli_reconcile_docs.py drives the real CLI against a stub daemon recording raw bytes (22 tests, 4 mutants killed, base control 19/21 red on origin/main); tests/test_curated_pattern_agreement.py


- **check-docs step 8 — every merged fork PR must carry a fork-changes entry** ([`9db6577`](https://github.com/techempower-org/mempalace/commit/9db6577))
  ``check-docs.sh`` verified render parity, sha resolution, sha ancestry and
  upstream PR states, but never that a merged fork PR documented itself. #517
  was green on every check with **no entry at all**, and nothing would have
  surfaced it later — ``--next-seq`` and the renderers are happy with any
  subset. The checker answered a narrower question than its name, which is
  #516's twin and the failure-shape index's own class (#505).

  Step 8 lists squash-merge commits since a baseline by the trailing
  ``(#NNN)`` every squash carries, and requires either a ``fork_pr: NNN``
  entry under ``docs/fork-changes/`` or a reasoned line in
  ``docs/fork-changes-no-entry.txt``. The baseline is ``6da87755``, the
  commit that introduced the per-entry layout **and** the ``fork_pr`` field
  (#480): before it the field did not exist, so "missing" would be meaningless
  for the ~137 older entries. It reads ``git log`` only and never the GitHub
  API — a docs check that needs the network is one that gets skipped.

  Warn-only by default so the residue can be worked; ``--strict`` fails. A
  bare number in the allowlist is **refused**: an allowlist records WHY, or it
  is a mute button and the next person cannot tell a deliberate omission from
  an abandoned one.

  The backlog was enumerated by hand before the step was written — 20 squash
  commits since the baseline, 19 carrying ``fork_pr``, exactly one missing —
  and the step reports exactly that set. The one is #495, the docs-tooling
  sweep (``scripts/maintain-fork-changes.py``) that rewrites landed
  ``commit: HEAD`` values across existing entries and adds no change of its
  own: the producer this allowlist exists for, and the pair this check
  consumes. A test verifies every allowlisted PR is genuinely missing an entry
  and genuinely in range, so the allowlist cannot drift into a mute button.

  *Tests:* 8 (test_check_docs_entry_coverage — fixture git repos under the project's tmp/)
  *Files:* `scripts/check-entry-coverage.sh`, `scripts/check-docs.sh`, `docs/fork-changes-no-entry.txt`


- **30 failure-shape records as drawers, a recall harness, and a section 5 that runs** ([`42b3319`](https://github.com/techempower-org/mempalace/commit/42b3319))
  The #503 spec described a slice and it was never built: `docs/failure-shapes/`
  had 0 files, `scripts/failure_shape_recall.py` did not exist, and the falsifier
  table's columns were `outcome | reading` — interpretations with no queries
  behind them.

  **31 records, not 33.** The corpus counts 33 instances, but four of 2g-c6's
  eight are counted and never described: #503 gives their total, not their
  mechanisms, so they have no `asked`, no `answered`, and cannot be written
  without inventing them. §25.6 holds two distinct mechanisms that the
  section-unit count merged into one.

      33 counted  −  4 undescribed  +  1 (§25.6 split)  +  1 (added by review)  =  31

  The gap is stated in the spec rather than reconciled. Those four are real and
  are retrievable by nothing, which is a fact about the corpus, not a rounding
  error — and a count-based acceptance check would have passed at 33 files with
  four invented ones.

  The 31st arrived from review: `docstring-asserts-an-unimplemented-control`,
  accepted by `oracle-issue-audit` with two instances — this PR's rename control
  (a docstring asserting "a renamed file must fail" over code comparing slug sets,
  which are invariant under rename) and PART 26.5 (`_fail_daemon`'s docstring
  naming three commands that call it zero times, scoping #499 to 4 verbs when 16
  were affected). Its instrument is prose adjacent to code, trusted because
  proximity reads as authority. Partition B-TBD accordingly, not blind: Oracle
  authored one of its instances.

  Each record carries `slug`, `shape`, `asked`, `instrument`, `answered`,
  `control_passed`, `direction`, `direction_basis`, `provenance` and
  `instances` in front matter, so it mines as one drawer into wing
  `memorypalace`. Content is parsed out of the spec's own tables rather than
  retyped, which caught its own bug: unescaping `\|` *before* splitting the
  markdown row turned an escaped pipe into a column separator and shifted one
  record's `direction` into its `answered` field.

  The harness reads only, reports recall@3 and first-hit rank, and prints **no
  aggregate across partitions** — pooling an authored partition with an
  independent one reports the author's recall as a reader's. A = 4 2g-sourced
  (this author), B-blind = 6 written blind by `oracle-issue-audit`, B-TBD = 20
  awaiting a lane that has never read the spec. Per Oracle's ruling, independence
  is checked against a corpus's sources, not its authors.

  Its set check is a two-way diff read from front matter rather than filenames,
  and it compares each slug to its own filename. The second half was missing at
  first, and the pre-registered rename control is what found it: a renamed file
  passed while the docstring asserted that renames must fail. The docstring
  described the design intent; the code checked something narrower — the shape
  this corpus exists to index, found in the instrument built to measure it.

  *Tests:* 5 (test_failure_shape_recall.py: refusal on a silent search, refusal names the slug, the guard can PASS, a hit for another record does not satisfy it, control phrase is usable). Plus four set-check controls re-run by hand — removed slug, renamed file, edited front-matter slug all exit 1; unmodified tree exits 0. Live read-only end-to-end: refusal fires on the real palace (exit 2) and --force-score prints its banner.
  *Files:* `docs/failure-shapes/`, `scripts/failure_shape_recall.py`, `docs/specs/2026-09-17-failure-shape-index.md`


### Changed


- **failure-shape index follow-up: overlap columns, record-set and markdownlint gates, schema README** ([`d950b11`](https://github.com/techempower-org/mempalace/commit/d950b11))
  Six items queued during #531's review, one PR (Part of #524, #503).

  **Harness** (`scripts/failure_shape_recall.py`): two token-overlap columns beside
  each rank — the trigger's vocabulary against its `expected_slug`, and against the
  record's `asked` + `answered` text (`|T ∩ G| / |T|` over stopword-stripped token
  sets; `n/a` when the trigger has no tokens, never `0.0`). **Reported, never
  subtracted**: a high overlap explains a hit, it does not discount one. Trusted only
  after a two-way control: a trigger built from the slug's own words scores 0.50 /
  1.00, a disjoint one scores 0.00 / 0.00, and the two arms differ. `--overlap-only`
  computes the columns with no search and no corpus control, so the existing rows
  could be characterised without touching the palace: B-blind shares slug vocabulary
  (mean 0.23) more than A does (0.04) — consistent with B-blind having had the slug
  list — and A shares `asked`/`answered` vocabulary (0.37) more than B-blind (0.16).
  A characterisation, not a verdict. `docs/failure-shapes/README.md` is no longer
  read as a record (it has no front matter and would have failed the set check).

  **check-docs** gains two steps. Step 8 runs `--check-set-only`: the record set had
  passed at every step of #531 — by hand — which stops being true the first time the
  spec's runnable table is edited without the files. Step 9 runs markdownlint over
  CI's own glob set, read from `.github/workflows/lint-docs.yml` so local and CI
  cannot drift; it warns (never silently passes) when no runner is installed and
  fails when one is present and red. Positive control: the new script run on the
  pre-squash tree of #531 (its intermediate CI head, the one CI flagged) reports the
  MD052 CI found there; on `42b33192` plus this PR it lints 146 files clean.

  **Spec**: the two bare "33 on record" echoes now say *seed* corpus, with the
  shipped 31 named beside the first; §5 states the record file shape — `<slug>.md`,
  YAML front matter, slug == filename stem, enforced by `--check-set-only`. The
  earlier "as YAML" sentence had already been removed by #531; the spec at
  `42b33192` names no extension at all, so this states one rather than fixing one.

  **`docs/failure-shapes/README.md`**: the field list with types, the slug-equals-
  filename rule and what enforces it, the provenance vocabulary and why partitions
  are never pooled, and one line — do not wrap a value that already carries
  backticks — with the seventeen-file incident that earned it.


- **401/403 are 64 and 404 stays 2; every daemon-failure JSON carries error, code and source** ([`8408188`](https://github.com/techempower-org/mempalace/commit/8408188))
  Three issues, one defect at three layers: the transport discarded the HTTP
  status, so the renderers could not tell a refusal from an outage, so each
  call site invented its own answer.

  **#518 — 401/403 are 64, 404 stays 2.** `_call_daemon_rest` and
  `_patch_daemon_rest` returned `None` for 404, 401 and 403 alike.
  Measured on 7ed80f03 against a stub daemon: `status`, `stats` and
  `wings` exited **2** for every one of closed-port / 401 / 403 / 404, all
  with "palace daemon unreachable" and no branchable key in the payload. A
  wrong `PALACE_API_KEY` was indistinguishable from an old daemon.
  `doctor` was worse — it reported
  `unreachable @ …: 'NoneType' object has no attribute 'get'`, leaking an
  AttributeError into the user-facing line.

  After: 401/403 exit 64 with `code: auth_failed`; 404 and transport
  failures stay 2. 404 still returns `None` deliberately, because six call
  sites read `None` as "fall back to MCP" and a missing route is
  unavailability for that verb. The 404 assertion is unchanged; the
  combined test was split because two of its three codes now differ.

  The routing is centralised in `_fail_daemon` rather than left to each
  site's `except` order: of the eight `_call_daemon_rest` consumers only
  five catch `DaemonRequestError` before `DaemonError`, so raising alone
  would have fixed five and silently left `_fast_hits`, `cmd_status` and
  `cmd_doctor` reporting a refused credential as an outage.

  **#521 — option C, applied everywhere.** Every daemon-failure JSON now
  carries `error` (prose), `code` (a branchable key), `source`, and
  `status` when an HTTP exchange produced it. `error` holds prose in
  every writer, so the 20+ readers that print `.error` are unaffected and
  `code` is purely additive. The window/source family keeps `message` as
  a duplicate of `error` for one release, deprecated in the docstring and
  in the header contract.

  `_window_route_failed`'s 401/403 moves 2 -> 64. #512 chose 2 there
  deliberately. Its docstring, verbatim:

      * **401/403 -> 2**, naming *auth*. Deliberately NOT the deploy message:
        a key mismatch reported as "deploy a newer daemon" is a refusal
        naming the wrong reason.

  That argument is about the MESSAGE and it still stands — an auth failure
  must not be reported as "deploy a newer daemon". Option C preserves it
  twice over: the prose in `error` still names the credential, and
  `code: auth_failed` distinguishes it from `code: route_missing` without a
  reader parsing English. Only the exit code moves, because a refused
  credential is "the daemon answered and rejected a well-formed request",
  which the #44 contract numbers 64.

  `cmd_doctor` is fixed here too, and it is the sharpest illustration of why
  the transport had to carry the status. Before: a 401 reached `data.get(...)`
  on a `None`, and the AttributeError was swallowed by the blanket handler and
  rendered as `unreachable @ <url>: 'NoneType' object has no attribute 'get'`
  — a Python error shown to an operator as an outage. Measured during this
  change: making 401/403 raise **relocated** that leak to 404 rather than
  removing it, because 404 still returns `None` and the `.get` still ran. Both
  halves are now named: "refused the credential (401) — check PALACE_API_KEY"
  and "/status/fast is missing — older daemon".

  Out of scope and named as such: the 31 client-input `{error, hint}` /
  `source: "cli"` sites. Those are `_fail_client`'s domain; attaching a daemon
  `code` and `source: "daemon"` to an argument-parsing error would be wrong.

  `_window_daemon_get` is deliberately not folded into the shared
  transport: it returns a result for every non-2xx while
  `_call_daemon_rest` raises, so folding means rewriting its consumer from
  result-driven to exception-driven rather than deleting a wrapper.

  **#508 — `main()` propagates a handler's exit code.** The symptom no
  longer reproduces (#509 switched the drain path to `sys.exit`), but the
  dispatcher still discarded return values, leaving the trap live for the
  next handler that returned one. The obvious one-liner is harmful:
  `cmd_sync` returns a `SyncReport`, and `sys.exit(<non-int>)` exits 1
  after printing `repr()` to stderr — so `sys.exit(dispatch[...](args))`
  would turn a successful `mempalace sync` into a failure. The guard is
  `isinstance(rc, int) and not isinstance(rc, bool)`; a mutation to the
  naive form kills three tests.

  Header contract updated: on a 4xx, what decides 2 vs 64 is who could not
  proceed, not the status number.


### Fixed


- **a daemon error object (-32003 busy, or any error body) is an ERROR with a code, never 0 hits** ([`3aca75e`](https://github.com/techempower-org/mempalace/commit/3aca75e))
  Measured on production while probing #526: a saturated daemon answered
  ``/search/hybrid`` with HTTP 200 and a JSON-RPC error body —
  ``{"error": {"code": -32003, "message": "daemon busy: 8 MCP tool call(s) in
  flight (PALACE_MCP_TOOL_MAX_INFLIGHT=8)"}}``. The REST transports returned
  it verbatim, the search helpers read ``.get("results") or []``, and the CLI
  printed **0 hits, exit 1** — "the palace was reachable and had nothing to
  say". A busy daemon was indistinguishable from an empty corpus, and the
  depth banner would then have said no curated document was in the top N.
  That is #526's own error class: a statement about the store that is really
  a statement about something else.

  One classifier, ``_raise_if_daemon_error_object``, keyed on the PAYLOAD (a
  dict with ``error`` and neither ``results`` nor ``result``), is called by
  all three transports — REST GET, REST POST and the MCP tool call — so every
  producer agrees. ``-32003`` or a message containing "busy" raises
  ``DaemonBusyError``; any other error object raises ``DaemonError`` with the
  ``"daemon error"`` prefix ``_fail_daemon`` keys its reachable line on.
  ``cmd_search``'s except now goes through ``_fail_daemon`` (the one
  search-shaped site #536 did not reach), whose new busy branch emits a dict
  LITERAL under #536's contract — ``error`` prose, ``code: "daemon_busy"``,
  ``source``, ``detail`` (the daemon's own words), ``route`` — exit 2. It is a
  literal on purpose: the contract test walks literals only, so this is how
  the key documented in the header is shown to be emitted rather than dead
  vocabulary. ``daemon_busy`` joins the header's documented set and the
  test's ``BRANCHABLE_CODES`` together.

  Where the failing call is an optimisation — the deeper fetch (#534) and
  auto-mode's hybrid fallback — the real hits are still returned and the
  daemon's words travel in ``warnings``, which the search header already
  prints, so ``curated_first_rank: null`` is read as "the depth was not
  checked", never as "nothing curated exists". This replaces a pre-registered
  "exit 2 on a busy deeper fetch" that would have contradicted the tested
  contract that the deeper fetch is an optimisation, never a dependency.

  *Tests:* 15 new (test_search_daemon_error_object: hybrid/fast/prose busy → exit 2 + code, non-busy → daemon_error, deeper-fetch and auto-fallback degrade with the daemon's words in warnings + header prints them, daemon_busy documented AND emitted as a literal, classifier pass-through/busy-by-code/by-message/string error, MCP busy is the same exception); BRANCHABLE_CODES gains daemon_busy
  *Files:* `mempalace/cli.py`


- **identical-text hits from different paths are collapsed before the curated deep fetch and the reserved slot** ([`a5d8903`](https://github.com/techempower-org/mempalace/commit/a5d8903))
  A document mined at two paths — ``docs/foo.md`` and its
  ``docs/rescued-from-vartmp-20260905/foo.md`` copy — comes back twice, so a
  ``--limit 3`` spends two of its three slots on the same words (#526).
  Existing mechanisms were checked first: ``prefer_curated`` reorders
  near-duplicates but never removes, and the searcher's
  ``_dedupe_rendered_hits`` keys on the SAME path and closet hits only.

  ``result_ordering.collapse_identical_text`` keys on the text with
  whitespace runs collapsed — nothing looser, so a one-line edit between two
  copies stays two documents. The first occurrence keeps the ranker's slot; a
  later higher-trust copy (memory < file < transcript < diary) takes it and
  inherits the bookkeeping — same words, the copy a reader can cite. The kept
  hit is marked on both channels: ``duplicates_collapsed`` and
  ``duplicate_of`` in ``--json``, ``⟨N identical copies collapsed⟩`` in every
  prose renderer from one producer, with one test per renderer.

  It runs BEFORE the depth decision and the reserved slot on the fast, hybrid
  and MCP-fallback routes, and on the deeper list, so the trigger,
  ``curated_first_rank`` and the truncation all see one list. The deep fetch
  now also fires when a collapse left the shallow list shorter than the
  requested limit — one extra call, only when a duplicate was actually seen;
  the common path still makes one call.

  Two existing fixtures had two hits with identical text — exactly the shape
  this collapses — and were given distinct texts so each test keeps testing
  what it names (a failed second call; one compact line per hit).

  *Tests:* 17 new (test_search_dedup: helper — keep-first, whitespace identity, curated copy takes the slot, distinct text survives, idempotent/tolerant; cmd_search — refill via one deeper call, collapse before reservation, no extra call on the common path; prose mark per renderer table/full/compact + plural + unique-hits negative; a hit that is both promoted and a collapse anchor shows BOTH markers, per renderer + JSON); 3 existing fixtures given distinct texts
  *Files:* `mempalace/cli.py`, `mempalace/result_ordering.py`


- **the search banner states the DEPTH, never the store — three cases keyed on curated_first_rank** ([`0d44883`](https://github.com/techempower-org/mempalace/commit/0d44883))
  "no curated document matched" was a claim about the STORE. What the header
  measured was the RETURNED SET, and in a wing whose curated layer begins at
  rank 14-27 the sentence was true of the result and false of the corpus.
  Two sessions read it as "this project has nothing curated on that" (#526).

  Three cases now, on one result object, keyed on the ``curated_first_rank``
  field #534 produces:

  * curated ranked inside the limit → nothing said about curation;
  * curated promoted from rank K → "1 curated hit promoted from rank K; the
    curated layer in this wing begins there — widen the pool with --limit 30";
  * none within the deep fetch → "no curated document in the top N", with NO
    rank clause because no K exists.

  The advice names the mechanism: the requested limit sizes the hybrid fusion
  candidate pool (#534), so ``--limit 30`` is "widen the pool", not "scroll
  further down". The banner never fires when there are no hits, so an error
  path cannot print it.

  Producer/consumer test written before the producer shipped:
  ``tests/test_search_banner_contract.py`` drives one result object from
  ``curated_first_rank`` to the rendered banner across all three cases and
  asserts the printed K equals the K in ``--json`` (parametrised at 14 and
  27). A banner whose number disagrees with the field is worse than none.

  The all-transcript / transcript-plus-diary split is dropped from the header;
  the per-hit ⟨transcript⟩ / ⟨diary⟩ tags carry it. ``all_transcript()``
  therefore has no production caller — kept as a tested predicate with its
  docstring corrected. Three #477 banner tests updated to the new wording, one
  now asserting the phrase "no curated document matched" is ABSENT.

  *Tests:* 8 new (test_search_banner_contract: three cases, K-equality at 14 and 27, never-claims-empty, json null, quiet); 3 #477 banner tests updated
  *Files:* `mempalace/cli.py`, `mempalace/provenance.py`


- **--limit 3 reaches the curated layer — conditional deep fetch plus one reserved, marked slot** ([`69fd30c`](https://github.com/techempower-org/mempalace/commit/69fd30c))
  In a wing with ~941K transcript drawers ``mempalace search --limit 3``
  returned three session transcripts and the banner said no curated document
  matched, so the reader concluded the corpus held nothing. The first curated
  document ranks 14-27 (#526).

  **Two causes, both measured on production before the fix was written.**

  The requested limit sizes the hybrid *fusion candidate pool*, not just the
  cut: ``limit=3`` and ``limit=30`` return different top-3 drawers for the
  same query, while the bm25 route is stable across limits, and repeated
  identical calls are deterministic so this is not drift. At ``--limit 3`` the
  curated document is not ranked below the cut — it is never a candidate.
  #477's widen already fired here, but computed ``min(n*2, 40)`` = **six** at
  limit 3 while the curated layer begins at 14: it fired and landed short.

  And #477's ordering cannot lift it. That ordering is bounded to
  near-duplicates by design, and two review rounds hardened the bound. Measured
  similarity between the first curated hit and the transcripts above it:
  0.0/0.0/0.0 on one query and 0.008 on another, against a 0.35 threshold.
  #477 fixes *a transcript that quotes the card*; this is *the same topic with
  no shared 3-grams*. A re-rank is the wrong instrument.

  The fix is therefore a conditional deeper fetch to ``max(limit, 30)`` — a
  floor, not a multiple — fired only when the shallow result has no curated
  hit, and then **one reserved slot**, the last of the N, for the top curated
  hit in the ranker's own order. The promotion is marked on both channels:
  ``promoted: true`` and ``promoted_from_rank`` on the hit in ``--json``,
  ``⟨curated, promoted from rank K⟩`` in prose, and a top-level
  ``curated_first_rank`` carrying the rank in the deep fetch *before*
  reordering — after reordering it would be 1 almost every time and say nothing
  about corpus depth. A silent promotion would be #526's own error in reverse.

  Conditional because depth is not free: a limit-30 hybrid call on wing 2g
  measured 19-22 s (#533). Measured after, interleaved, n=2 per arm: base
  14.49/14.46 s vs head 14.33/15.92 s on the hybrid-fallback query, and
  0.18-0.26 vs 0.16-0.24 s on the bm25 route — no measurable regression,
  because the cost is the hybrid call itself rather than the row count.

  Acceptance on production, wing 2g, ``--limit 3``, five pre-registered
  queries, **as measured 2026-09-18 ~07:50 PDT**: four returned a curated hit
  where the base returned zero (K = 15, 27, 15, 9 promoted into the last slot);
  the fifth found no curated document within depth 30 on the bm25 route it
  takes, and reported ``curated_first_rank: null`` rather than inventing one.
  The K values are a snapshot: wing 2g is re-mined continuously and a
  re-run hours later read two of the queries at 0 hits on both arms and the
  fifth at K=8, with no code change. The durable check is the invariant
  above — a curated hit within the deep fetch is always visible at the limit,
  always marked, and ``curated_first_rank`` is the pre-reorder rank — not the
  numbers.

  The marker is produced once (``_promotion_tag``) and rendered by every prose
  renderer — ``table`` (default), ``full`` and ``compact`` — each under its own
  test. The first cut marked ``compact`` only, so the default view shipped the
  very silent promotion the slot exists to avoid (Oracle PART 44 on #534).

  *Tests:* 18 new (test_search_depth: depth floor, conditional trigger, curated_first_rank pre-reorder + null, reservation last-slot/marking/edge cases, prose mark per renderer: table, full, compact, plus a ranked-not-promoted negative); 3 #477 tests updated to the new contract
  *Files:* `mempalace/cli.py`


## [2026-09-17]


### Added


- **`mempalace window` walks a wing chronologically; `mempalace source` lists one file's drawers in order** ([`95a9385`](https://github.com/techempower-org/mempalace/commit/95a9385))
  There was no way to ask the palace "what happened between these two
  timestamps". ``search --since`` filters a **ranked** search, so inside
  the window you get whatever scores highest rather than the sequence — a
  2g session kept landing on the same three high-scoring drawers and the
  question went unanswered four times in one night. ``list`` is
  insertion-ordered with no time filter at all, so against a 201K-drawer
  wing a date is ~200 pages away. And search hits carry a ``source_file``
  whose obvious follow-up — "the drawers from *that* file, in order" — had
  no command either.

      mempalace window --wing W --from TS --to TS [--room R]
                       [--limit N] [--cursor C] [--format json]
      mempalace source --file <transcript.jsonl> [--wing W] [--format json]

  **The time semantics are the palace's existing ones, not new ones.**
  ``--from`` inclusive, ``--to`` exclusive, wall-clock comparison, and a
  drawer with no ``filed_at`` excluded while a bound is active — the same
  contract ``list --since`` and ``search --since`` already use, because
  the daemon parses the bounds by *calling*
  ``mempalace.date_window.parse_window`` rather than with a second
  implementation (a test makes that helper raise and asserts the route
  surfaces it, so drift is prevented structurally rather than by
  convention). What changed is the performance envelope: the filter is now
  a SQL predicate instead of a Python pass after fetching every row.

  Two findings corrected the issue text on the way, both read read-only
  off production. **There is no ``created_at`` column** — the live table
  is ``id | document | embedding | metadata | wing | room | doc_tsv`` with
  no index on any time value; #500's "pgvector backend already indexes it"
  describes upstream's table, not the fork's shape that production runs.
  Time lives in ``metadata->>'filed_at'``. And **``filed_at`` carries two
  timezone conventions** (915,562 naive host-local, 5,474 ``Z``/UTC), so a
  wall-clock walk places 0.6% of drawers up to 7h out of position — a
  cross-surface defect rather than this verb's, filed as #506 with the
  measurements. #507 carries the index numbers and recommends *not*
  building one until #506 settles.

  Exit codes are written into ``cli.py``'s header table, because the
  interesting rows look alike from outside: 404 → 2 naming the minimum
  daemon version; 401/403 → 2 naming ``PALACE_API_KEY`` and deliberately
  **not** the version; 400/422 → 64 carrying the daemon's own message;
  transport/5xx → 2; an empty window → 1. The 401 row needed a new HTTP
  helper rather than ``_get_daemon_rest``, which collapses 404, 401 and
  403 all into ``None`` — reusing it would have reported a wrong API key
  as "deploy a newer daemon", a refusal naming the wrong reason.

  Verified end to end against a real daemon on a scratch postgres, and
  against the **production** daemon for the 404 path (1.9.x returns 404
  for ``/window``, so the message was tested against the condition it
  describes rather than a simulation — and since exit 2 also covers a
  transport failure, the message was read, not just the code). Chunk
  ordering came back 0, 1, 10 — numeric, not lexical, which is the "in
  order" #502 asks for.

  Pairs with palace-daemon#283 (``/window`` + ``/source``, v1.10.0).

  *Tests:* 35 (test_cli_window_source — three-layer wiring with the probes verified to fail independently, every exit-code row executed, the auth-vs-version distinction in both directions, and a real-binary probe)
  *Files:* `mempalace/cli.py`, `tests/test_cli_window_source.py`


- **design spec for indexing failure SHAPES, keyed on the action about to be taken** ([`43e6b0c`](https://github.com/techempower-org/mempalace/commit/43e6b0c))
  A design spec only — `docs/specs/2026-09-17-failure-shape-index.md`, no code.

  The 2g-c6 session reported eight errors in one night with a single shape: an
  instrument returning a **true** answer to a **narrower** question than the one
  asked, with a **passing** positive control. The memorypalace wave of 2026-09-11
  recorded eleven more and Oracle PART 25 six, so the spec opens with a seed corpus
  of 25 measured instances (21 individually citable — four of the 2g-c6 eight are
  not described in #503, and the spec says so rather than rounding the number up).

  The class matters because the corpus's standing remedy cannot see it. "Get a
  positive control before trusting a zero" assumes a failing control is available;
  here the control passes, because it proves the reader works rather than that the
  reader was aimed at the question asked. Every instance in the seed corpus was
  green at the moment it was wrong.

  Two things shape the design. First, 2g's `docs/LAWS-INDEX.md` measured why a
  correct corpus goes unread: n=11 arrival phrasings, 10 returning zero against
  cards that exist, while the terms that do work are the ones you only know if you
  already know the card. Retrieval succeeded exactly where it was not needed.
  Second, #497's pre-mutation hook already builds a short **action sentence** at the
  moment of a mutation and searches on it — so the query key exists and is produced
  at the right time; what is missing is anything on the answering side that a verb
  phrase can match. A failure-shape record would be the first record type in the
  palace whose key is a trigger rather than a subject.

  The spec deliberately does not propose shipping an index first. Its minimal slice
  is a labelled corpus plus a recall harness that interleaves baseline and candidate
  per query (#477 measured a card moving rank 13 → 1 on an unmodified tree inside
  30 minutes, so two-halves measurement is invalid here). Four falsifiers are
  written down, including the one most likely to produce a false success: triggers
  authored by the same lane that wrote the cards would reproduce 2g's
  "keyed-on terms work" regime and report it as a win, so the held-out phrasings
  have to come from a lane that did not write the corpus.

  Builds on what already exists rather than proposing new surfaces: `source_kind`
  (#452) classifies a curated shape card for free, #477's curated-above-transcript
  ordering already puts it on the right side of the ranking, and `why`, `tunnels`,
  `rate` and the AGE graph each have a role with no new route.

  *Files:* `docs/specs/2026-09-17-failure-shape-index.md`


### Changed


- **a daemon outage exits 2 (palace unavailable), not 1 (no results)** ([`4c6a8d0`](https://github.com/techempower-org/mempalace/commit/4c6a8d0))
  ⚠️ **Issue-number correction.** This work and its predecessor were labelled
  `#476` from a plan note; `#476` is actually "maintain-fork-changes.py:
  positional #NN resolver writes wrong shas" and is unrelated. The real issue
  is **#523**. The predecessor's squash subject says `#476` and cannot be
  rewritten — its entry and the changelog were never affected.

  `_fail_daemon` exited **1** — "no results" — for every daemon outage. It
  still does on main; this is the first change that moves it. A command
  reporting "no results" when the daemon is down sends the reader looking
  for missing data instead of a missing daemon: the defect family this
  wave exists to remove, sitting in the exit status after being fixed in
  the prose.

  The contract, restated in the header and now pinned by tests rather than
  only asserted in a comment:

      0   success
      1   no results — the operation RAN and selected nothing
      2   the operation could not run: palace unavailable, or a usage error
      64  the daemon answered and REJECTED a well-formed request (a 4xx)

  **1 vs 2 is the load-bearing line.** 1 means the palace was reachable and
  had nothing to say; 2 means the question never got asked.

  `_daemon_tool_or_fail`'s **message** is consolidated into `_fail_daemon`;
  **the wrapper remains**, with its six callers and its
  `DaemonRequestError` → 64 branch. It kept a copy for as long as it exited
  `1 if unreachable else 2` while the shared helper exited 1 for both —
  merging then would have forced one exit code onto two situations in six
  commands, as a "cleanup". The two now **converge**: transport moves
  1 → 2, JSON-RPC unchanged at 2, the distinction surviving in the prose
  and the `reachable` JSON flag.

  ⭐ `_fail_daemon_unavailable` is **not** folded, and the reason is the
  useful part. Its docstring said to delete it "if `_fail_daemon` ever does
  move to 2"; this moves it, and the cited test still passes — because it
  asserts only the exit code. The JSON shapes differ: `window`/`source` use
  `{"error": <key>, "message": <prose>}` across the family so a client can
  branch on `error`, while `_fail_daemon` puts the prose *in* `error`.
  Folding would have changed two verbs' machine output and every test would
  have stayed green, because nothing asserted the shape. **A retirement
  condition written in exit-code terms is satisfiable without being
  sufficient.** Its docstring now records the real condition — agree on a
  JSON shape — and a new test pins the family shape so the next attempt
  fails loudly. Convergence is tracked separately.

  `cmd_pending`'s unknown-action guard moves 64 → 2 and routes through
  `_fail_client`, so 64 means exactly one thing and a `--json` caller gets
  a document instead of prose on stderr.

  The header claimed 64 was "argparse default for parse errors". argparse
  exits **2**, and nothing subclasses `ArgumentParser` or overrides
  `error()`, so that row described a behaviour the CLI never had. It
  survived for years because the contract lived in prose nothing executed,
  so two tests now make it falsifiable: one asserts the header says what
  the code does, the other asserts the *absence* of an `ArgumentParser`
  subclass.

  ⚠️ The test worklist was derived by **execution**, not grep — flip the
  helper, run the suite, classify every failure — because two careful greps
  were 3-4× short. A test named `test_daemon_unreachable_exits_1` asserts
  only the exit code and never quotes the message, so no text search finds
  it. The counts, by unit, because they are not the same thing: **19 files**
  pin this behaviour (the invariant), **49 tests** fail when the helper is
  flipped back, and the change moved 43 assertions plus one constant
  covering two more. 42 was the derivation-time figure, invalidated twice
  within the hour. **A derived list is a snapshot too**, and a number that
  migrates between units stops being a measurement.

  All 45 are outage expectations. Zero no-results assertions appear — not
  "none found" but *cannot* appear: `_fail_daemon` is only reachable from
  daemon-failure branches. The ~31 files asserting 1 for genuine no-results
  are untouched and still pass; flipping those would re-create the wave's
  defect inside its own fix.

  *Tests:* 45 updated across 19 files (execution-derived), 32 renamed off `_exits_1`; 8 new in TestTheContractItself incl. argparse-exits-2, the ArgumentParser-subclass absence probe and the header-vs-code probe; 1 new window/source JSON-shape guard
  *Files:* `mempalace/cli.py`


- **the daemon-unreachable message is written once, not hand-copied at 22 places** ([`58f8302`](https://github.com/techempower-org/mempalace/commit/58f8302))
  `palace daemon unreachable at` was written out by hand at **22 places**.
  Twenty now route through `_fail_daemon`; two remain on purpose.

  They were never 22 copies of one block, and reading them rather than
  counting them is what found that. There were **four distinct messages**:
  12 interpolating the exception, 5 with no exception at all, 2 carrying
  `/cypher returned {status}` wording, and `cmd_wings` going through
  `_read_family_fail` with a leading blank line, an `  ERROR: ` prefix and
  no diagnostics clause. Functions holding two occurrences held one of the
  first kind and one of the second — not two copies of one thing.

  ⭐ The five exception-less sites are the `data is None` case:
  `_call_daemon_rest` returns `None` on 404/401/403 and **nothing is
  raised**, so there is nothing to interpolate. Those sites name the
  failing route in their JSON instead — the only identifying information a
  404 leaves behind. The five prose sites and the five route-naming JSON
  payloads are the *same five sites*; that correspondence is design, not
  drift, and it is why the helper gained `route=` and `**extra` rather
  than just taking an exception:

      def _fail_daemon(err, want_json, *, route=None, **extra) -> None

  A helper that could not express what the call sites already said would
  make the CLI report **less** than it did — the defect this wave exists
  to remove, wearing the costume of a cleanup. Dropping a JSON field is a
  breaking change to a machine interface and is invisible to a prose diff:
  a script reading `.status` simply starts getting `null`.

  17 of the 20 sites are byte-identical afterwards on **both** channels.
  Three changes are declared rather than claimed away: the two `/cypher`
  sites rearrange their prose while their JSON stays identical; `cmd_wings`
  normalises on both channels, losing a JSON error that was a pre-rendered
  sentence embedding the daemon URL; and all twenty gain `_fail_daemon`'s
  "rejected the call" branch, so a server-side JSON-RPC error no longer
  prints "unreachable" — a fix of the #499 class, an error named for the
  layer that noticed rather than the layer that failed.

  `_daemon_tool_or_fail` keeps its own copy and is deliberately **not**
  consolidated here. It is not a duplicate: it exits `1 if unreachable
  else 2`, and its docstring says why — "the operator response differs and
  the sibling commands' single 'unreachable' message is actively wrong for
  the second". Folding it in while `_fail_daemon` exited 1 for both would
  have destroyed a deliberate distinction in six commands and shipped it
  as a cleanup. It converges in the follow-up that makes the codes agree.

  ⚠️ Nothing in the existing suite broke — not one test. Four distinct
  live messages, one with a different prefix and no diagnostics clause,
  and the suite was green across every one. The divergences were
  **untested behaviour**, which is how a 22-site hand-duplication survives:
  a prose diff says "no change" and a green suite agrees, because neither
  was watching. The new tests are JSON-first for that reason.

  *Tests:* 9 (test_cli_fail_daemon_one_message.py: helper shapes x4, per-route JSON x3, literal-count probe, cmd_wings normalisation); 3 mutations each killing a specific test
  *Files:* `mempalace/cli.py`


### Fixed


- **daemon-strict `mempalace mine` sent `mode: null` and every mine 422'd** ([`be81aa7`](https://github.com/techempower-org/mempalace/commit/be81aa7))
  Upstream v3.8 made `--mode` default to `None` so an unset flag could
  inherit a per-source default. `cmd_mine` normalizes it once at the top —
  `mode = getattr(args, "mode", None) or "projects"` — under a comment
  saying every branch below *and the daemon payload* read it.

  ⭐ **One branch did not.** The daemon-strict call passed `args.mode` raw,
  128 lines after the normalization, while the sibling payload eight lines
  earlier used the resolved value. So the daemon's `MineBody` rejected
  every daemon-strict mine:

      422  {"loc": ["body", "mode"],
            "msg": "Input should be a valid string", "input": None}

  That is why a grep cannot find this class of defect: the token
  `args.mode` is identical at a correct site and a broken one, and only the
  *distance from the normalization* differs. The audit was an AST walk over
  every dict literal carrying a `"mode"` key and every call passing
  `mode=`, which found four sites where the report named one.

  Measured before the fix, daemon-strict with no `--mode`: **every input
  shape that reached the POST sent null** — a directory with or without
  `--wing`, with `--background`, with `--no-tunnels`, and a prose file. The
  one shape that did not was a `.jsonl` transcript, and only because it
  never reached the daemon: the mineable-path guard stops it locally at
  exit 2, which is separate and intended.

  Four sites, one class:

  * the daemon-strict call now passes the resolved `mode`;
  * `_forward_mine_to_hub` normalizes too — it posts to a `mempalace serve`
    hub rather than the daemon, so it is a different consumer and a latent
    case rather than the reported one;
  * `_post_daemon_mine_cli` **refuses** `None` instead of substituting its
    default. Substituting would trade a loud 422 for a silently wrong
    corpus: a caller meaning "projects" would mine in "convos" and nothing
    would say so;
  * ⚠️ `pending drain`'s poster used `request.get("mode", "convos")`, and a
    `.get` default does **not** fire on a present-but-null key. With the
    seam now refusing `None`, a queued `"mode": null` would have raised
    inside `pending_queue.replay`'s loop and taken every remaining request
    with it. The seam's strictness created that hazard two files away,
    which is why the fix audited the seam's CALLERS and not only the sites
    that build its payload.

  The tests assert on what goes **on the wire** — the producer is `cli.py`
  and the consumer is the daemon's `search_models.MineBody`, in another
  repository — because a unit test reading a local variable would have
  passed throughout the outage. A structural test walks the AST and fails
  if any payload reads `args.mode` raw again.

  *Tests:* 12 (test_cli_mine_mode_payload.py: 5 input shapes against a real stub HTTP daemon recording the body, explicit-mode control, seam refusal x2, AST guard; test_pending_drain_null_mode.py: null/missing/explicit queued mode). 4 mutations, each killing its own tests: revert the call site (6), the hub payload (1), the seam guard (2), the drain fallback (1).
  *Files:* `mempalace/cli.py`


- **check-docs examines every mention of a PR, not just the first, and matches state words as words** ([`7ed80f0`](https://github.com/techempower-org/mempalace/commit/7ed80f0))
  `scripts/check-docs.sh` step 4 did `grep … | head -1` per document, so only
  the FIRST line mentioning a PR number contributed to that document's claimed
  state. The check answered *"does the first mention agree?"* rather than *"do
  all mentions agree?"*, and a drifted claim appearing after a correct one was
  invisible.

  Reproduced on the real repo before the fix: a stale open-state line for
  #1377 (MERGED upstream), appended to the end of README.md, left check-docs
  reporting `✓ all 245 PR references match upstream state`. The appended line
  was confirmed to be inside the instrument's own match set first — a control
  that is present but never looked at produces "did not fire" for the wrong
  reason, which is indistinguishable from "no drift".

  The control sentence is deliberately NOT quoted verbatim here. Quoting it
  would re-supply a parseable claim about #1377 and make this very entry trip
  the checker it documents — the `self-quoting-retraction` shape recorded in
  the #503 spec, which is how the matcher fix in #511 went green, then warned
  again once its own changelog entry landed. Verified: this file now reads as
  a MERGED claim for #1377, which is what #1377 actually is.

  Three defects, one scan:

  - **Only the first line was read.** Now every matching line is, with the
    multi-PR commentary skip applied per line rather than zeroing a whole
    document's claims.
  - **No right boundary.** The claim scan used `(#$n|/$n)`, so `#45`
    matched `#452` and `/45` matched `/459efab`; the commentary scan
    beside it used `[^0-9]`, so the two loops could read different lines and
    reach a conclusion neither supported. One scan, one regex, anchored on a
    non-digit or end of line.
  - **State words matched as substrings.** "opencode", "openai-compat" and
    "reopened" all contain "open" and were read as a claim that the PR is OPEN.
    Latent while one line per document was examined; amplified the moment every
    line is. Now matched as whole words.

  Measured differentially against the whole repo with every PR stubbed MERGED:
  7 findings before, 7 after — and **five different ones in each direction**.
  Five false positives removed (#45 read off a line about `#452`; #56, #463,
  #1567 from "OpenCode" / "openai-compat" / ".opencode/") and five real claims
  found that had never been looked at (#23, #168, #665, #1087, #1094, each an
  explicit `(OPEN)` or "stays open"). The unchanged total is the trap: a
  reader checking whether the count moved would conclude nothing had.

  Also removes both of the file's shellcheck errors (SC1087, `$n[` read as
  array indexing) without adding any.

  Known limit, asserted in a test rather than left implicit: when one clean
  line claims the true state and another claims a different one, drift cannot
  be told from history and the PR is skipped. `#1024` in FORK_CHANGELOG.md is
  exactly that shape — "pushed to the open #1024 PR branch (squash-merged
  upstream)" alongside an authoritative "(MERGED)" — and is correct
  documentation of a merged PR. It is the only such pair in the repo.


- **check-docs must not match a PR number against a commit-sha prefix** ([`80e2c29`](https://github.com/techempower-org/mempalace/commit/80e2c29))
  `scripts/check-docs.sh`'s PR-state step extracted candidate numbers as `#NNNN`
  but then matched them per-document as `(#$n|/$n)`. A PR number is also a valid
  commit-sha prefix, so `/459` matched `.../commit/459efab` — and the README line
  carrying that sha reads *"purge / prune / mined share one **open**-and-refuse
  sequence"*. Upstream `MemPalace/mempalace#459` is CLOSED, the substring test saw
  that state word, and the checker reported drift against a document containing no
  such reference at all (`grep -c '#459' README.md` → 0).

  ⚠️ Note the line above: naming the number and the state word together is
  deliberate. An earlier draft of this entry put them on separate lines and
  **re-triggered the very warning it documents** — the checker reads the first
  matching line, saw the quoted state word without the actual state, and warned.
  2g cards this shape as *a retraction quotes its target*: documenting a
  string-matched defect reintroduces the string. Keep the real state adjacent to
  the reference.

  The matcher now requires `#$n` or `/pull/$n`. `/pull/N` references are real in
  these docs — `/pull/1000`, `/pull/1021` and others — so deleting the slash
  alternative outright would have blinded the check on genuine URLs; narrowing it
  is what keeps the function and drops the collision.

  Twelve numbers currently referenced in the docs prefix a referenced sha (#22,
  #45, #46, #47, #59, #63, #69, #82, #86, #167, #428, #459). Only #459 warned,
  because only that line happened to carry a contradicting state word — so the
  other eleven were latent, not absent. `STRICT_PR_STATE=1` promotes these
  warnings to errors; anyone enabling it would have gone red on false positives
  and most likely "corrected" accurate documentation.

  Controls in both directions, because the obvious wrong fix here is to silence
  the check rather than aim it. (a) The #459 warning disappears and the other
  eleven collisions cannot fire. (b) A fixture claiming an OPEN state for upstream
  #1000, which is MERGED, still warns — plus a negative control (same fixture
  with no state word) proving that WARN is not a constant. The first version of
  that harness reported BLIND for both arms and would have condemned a correct
  change; the cause was a field delimiter colliding with the pattern syntax, and
  the tell was that the arm reporting no warning contradicted the behaviour the
  fix exists to remove.

  Also records four instances in the #503 failure-shape spec and adds a
  `direction` field (`false-confidence` | `false-alarm`) to its record schema:
  the corpus is almost entirely false-confidence, so an index without the field
  answers *"my check says the fix broke it"* with cards about distrusting green.
  The seed count is re-derived from sources rather than from a summary line,
  which is what produced the original 25/21 figure — 33 on record, 29 citable,
  with the derivation shown per source and the unit named (Oracle PART 25 is
  eight *sections*; two of them hold two sub-errors each).

  One of the six new records, `own-vocabulary-grep`, carries a discriminator the
  spec previously lacked: a zero produced by searching your own vocabulary is a
  retrieval problem when you know it is a miss, and a **false finding** when it is
  consumed as a fact ("the row did not render", "the test does not exist"). The
  same failed search sits in either regime, so `direction` is a property of the
  consumer rather than of the mechanism — which is precisely what retrieval keys
  on.

  *Tests:* none (shell script + docs); both controls reproducible with a local control script
  *Files:* `scripts/check-docs.sh`, `docs/specs/2026-09-17-failure-shape-index.md`


- **diary read/agents work without a configured identity; the hook keys entries on the harness name** ([`7156162`](https://github.com/techempower-org/mempalace/commit/7156162))
  `diary read` refused without `--agent`/`MEMPALACE_AGENT_NAME`, and
  answered "No diary entries" to every name a reader could guess, while
  `list --wing 2g` plainly showed diary-room drawers (AUTO-SAVE,
  COMPACTION).

  Measured against the production daemon by read-only MCP calls:
  `diary_read(agent_name="claude-code", wing="2g")` returned the three
  AUTO-SAVE entries; `team-lead` and `2g-c6` returned zero. The hook's
  diary path never consults `identity.txt` or `MEMPALACE_AGENT_NAME` —
  `clients/hook.py` passes `agent_name=harness`, its own `--harness`
  flag (`claude-code` / `codex` / `gemini-cli`), which
  `tool_diary_write` lowercases into the `agent` metadata key. The
  writer is the harness; the reader was being asked for an identity that
  plays no part in the write, so no configured identity would ever have
  matched.

  `agent_name` is now optional on `tool_diary_read`: omitted, it keys on
  the drawers (room=diary, optionally one wing, newest first, `--limit`
  and `--since` honoured) and every row carries its own `agent` and
  `wing`, so a mixed listing can tell the reader which `--agent` to ask
  for next. New `tool_diary_agents` / `mempalace diary agents [--wing W]`
  enumerates the agent names present with a count and newest timestamp
  each — because the name is the harness, enumeration is the only
  reliable way to learn it. The L0 identity banner now says the identity
  affects writes only and that reads need none, naming both commands.
  Only `write` still requires an agent name.

  Scans are bounded and the payload carries `truncated`/`scanned`, so a
  capped count reports as a lower bound rather than a total; the cap
  exists because the daemon runs at its 2 GB cgroup ceiling
  (palace-daemon#256), making an unbounded metadata sweep a memory hazard
  rather than merely slow.

  A real-CLI probe refuted the first graceful-degradation guard: a daemon
  predating this change rejects an omitted `agent_name` at schema
  validation (`-32602: Missing required parameter`), which arrives as a
  DaemonError rather than the tool-error envelope the guard watched, so it
  would never have fired. Both shapes are handled, and the rewrite is
  conditional on our having omitted the agent.

  `cmd_diary` now dispatches on the action through a table. It previously
  had no sub-dispatch at all — `write` returned and every other action fell
  through to the read path, so a verb registered in argparse but unhandled
  ran a read, printed a plausible listing and exited 0. Measured before the
  fix: action "bogus-verb" called `mempalace_diary_read` and exited 0. An
  unknown or missing action is now a usage error (exit 2, via `_fail_client`,
  matching argparse's own parse-error code so the same user mistake does not
  split across two codes on whether the subparser happens to be registered),
  and the three action bodies are separate helpers so the dispatch is
  structural rather than a fall-through chain.

  Exit codes follow the #44 header contract: a read or `agents` that ran and
  selected nothing exits 1 (the message still prints; the code is for the
  caller's script), counted after the client-side `--topic`/`--since`
  narrowing. `diary read` on an empty diary previously exited 0.

  Tool surface 49 -> 50.


- **`pending drain` plans before it posts; a daemon 4xx reads as a request error, not an outage** ([`f7db659`](https://github.com/techempower-org/mempalace/commit/f7db659))
  Two commands whose **report disagreed with what happened**. Neither
  crashed; both answered confidently and wrongly.

  `mempalace replay` took no arguments, printed no description, and
  re-posted every request in `~/.mempalace/pending/*.jsonl` to the daemon as
  mine jobs. A session reading the name as "replay history" queued twelve
  mines against production. It is now `mempalace pending drain`, it says
  what it drains, and **nothing is posted without `--yes`**.

  The risk in that fix is the preview itself. `replay` de-duplicates per
  file, skips unparseable lines, and DROPS legacy whole-directory requests
  without posting them — so a plan counting raw lines would promise twelve
  and post nine, which is the same defect in a new coat. The plan therefore
  comes from `pending_queue.peek()`, which reproduces the drain's own filter
  chain and is tested against `replay` directly: `planned == posted`, not
  "resembles". `peek` cannot be "`replay` with a no-op poster", because
  `replay` claims each file by RENAMING it before reading a line — a dry run
  that is not dry. `replay` survives as a warning alias, inheriting the
  guard rather than routing around it.

  Separately, `list --wing 2g --room diary` printed *"palace daemon
  unreachable … see mempalace status for diagnostics"* while the daemon was
  up, answering, and explaining itself:

      GET /list?wing=2g&room=diary  ->  400
      {"detail": {"error": "room 'diary' is not in the canonical set", ...}}

  Every 4xx shared a bucket with a refused connection, so the error was
  named for the layer that NOTICED rather than the layer that FAILED, and it
  sent the operator to check daemon health instead of their own argument.
  The message they needed was already on the wire; the client discarded it
  and substituted a guess. So the fix is not a better message — it is to
  stop throwing away the one that arrived.

  `DaemonRequestError` subclasses `DaemonError`, so existing handlers keep
  working and the new `except` clauses are additive; 404/401/403 still fall
  through to `None`, because a missing route on an older daemon is a
  fallback signal, not a user error. Exit **64** per the contract `cli.py`
  has carried since #44 — not 2 ("palace unavailable"), which is what it
  printed.

      before  exit=1   palace daemon unreachable at http://<palace-host>:8085 …
      after   exit=64  daemon rejected the request (400): room 'diary' is
                       not in the canonical set (valid: architecture, …)

  What this does NOT fix: `diary` is a room that **exists** — 12,216 drawers
  in the `2g` wing alone, 79,753 across eight non-canonical rooms — and
  `/list` refuses to show any of them. `validate_room_or_raise` checks
  canonicality, and its own docstring says that check exists as typo
  protection for *search*; applied to a list filter it makes real data
  unreachable. That is daemon-side and raised there. This change only
  ensures the client relays the refusal instead of misattributing it.

  Both commands also switch from `return` to `sys.exit`: `main` discards a
  handler's return value, so a wholly failed drain printed `failed=1` and
  exited **0**. Reproduced against `origin/main` with the real binary; the
  structural cause is filed as #508.

  *Tests:* 24 (test_cli_pending_drain.py x15: peek read-only, planned==posted, --yes guard, alias, --help + dispatch probe; test_cli_daemon_4xx.py x9: 4xx vs outage, plain-text bodies, 404/401/403 fallthrough, exit 64, JSON envelope; plus 5 superseded cmd_replay assertions migrated to cmd_pending_drain)
  *Files:* `mempalace/cli.py`, `mempalace/pending_queue.py`


## [2026-09-11]


### Added


- **`doctor --curated` reports curated docs newer than what the palace indexed** ([`f308493`](https://github.com/techempower-org/mempalace/commit/f308493))
  The palace keeps serving a pre-edit copy of `CLAUDE.md` or `docs/*.md`
  until it is re-mined, and nothing says so. `doctor --curated` now reports,
  per file, whether the copy on disk has moved on since the palace read it.

  Opt-in, because the budget is real: the five existing checks run in ~405ms
  all together and the cheapest reliable source of recorded mtimes is one
  `mempalace_mined` call. Default `doctor` is untouched, measured at
  365-372ms on this branch.

  Staleness is decided by `provenance.source_stale` and nowhere else — it
  already owns the comparison, the 60-second grace window and the honest
  `None` cases, and a second notion here would drift from the one search
  uses. Recorded mtimes come from either the daemon's `max_source_mtime`
  (palace-daemon#266, one request) or `palace.prefetch_mined_set` locally;
  both already speak the same `{source_file: mtime|None}` shape.

  Four outcomes, and only the first is a failure: stale; never indexed
  (reliable, because the source list is an *enumeration* — "absent from a
  search's top N" would not be); undecidable; fresh. Unknown is never clean:
  a daemon predating the field, a source with no recorded mtime, a file this
  host cannot stat and a recorded time in the future all report undecidable.
  Of six sampled curated-doc sources in production, two have no recorded
  mtime, so reading `None` as fresh would silently clear a third of them.
  This deliberately disagrees with `prefetch_mined_set`, whose docstring
  says to treat `None` as stale — right for the miner, where re-mining is
  cheap, and wrong here, where it would fabricate "you edited this" out of
  missing bookkeeping.

  The cap discloses what it skipped. Returning only the capped list made the
  truncated tail unrepresentable — it could never populate stale / never
  indexed / undecidable — so the check printed a clean "N up to date" and
  exited 0 having examined a fraction of the files. Measured: 2g holds 795
  curated docs of which 745 went unexamined (6.3% coverage able to report
  clean), realmwatch 148/98, memorypalace 72/22. `_curated_doc_paths` now
  returns the pre-cap total, a truncated run can only ever be a warn, and
  the unexamined count is stated on EVERY outcome, because a failure that
  hides how much it did not look at is still under-reported. `CLAUDE.md`
  survives the cap by construction rather than by sorting before `docs/`.

  Two further defects surfaced by probing the real binary rather than only
  the unit tests. `add()` coerced `ok` with `bool()`, so every warn was
  stored as `False`: warns rendered as a failure glyph (the map's "warn"
  entry was unreachable) and flipped the exit code, both against intent
  already in the code, where `ok_all` tests `is not False` so a `None`
  passes. It went unnoticed because all five checks are green on a healthy
  host, so no warn had ever been rendered; a warn now exits 0. And run from
  a linked worktree every curated doc reads "never indexed" — true, since
  the palace recorded the main checkout's paths, and useless as a signal —
  so the check now says which situation it is in, because an alarming line
  that means nothing is how a check earns a deselect.

  *Tests:* 25 (test_doctor_curated_docs.py: enumeration x5, cap disclosure x3, tri-state x3, daemon tier x7, worktree note x2, gate x2, local tier x2, provenance delegation x1)
  *Files:* `mempalace/cli.py`


- **mempalace tunnels --rebuild --wing W — refresh the derived graph on purpose** ([`18fd745`](https://github.com/techempower-org/mempalace/commit/18fd745))
  After the #474 wave the derived graph — cross-wing topic tunnels,
  within-wing hallways, cross-wing entity tunnels — refreshes **only as a side
  effect** of a full-directory mine that actually files drawers.
  palace-daemon#262 skips unchanged transcripts, the zero-upsert short-circuit
  skips mines that filed nothing, ``--no-tunnels`` skips it explicitly, and
  palace-daemon#264 has the daemon skip it for single-file and
  ``.claude/projects/*/memory`` targets. Each of those is right on its own;
  together they left no way to say "refresh the graph" deliberately.

  ``mempalace tunnels --rebuild --wing W`` is that way, and it also closes a
  gap the skips open: ``_compute_entity_tunnels_for_wing`` reads EVERY wing's
  hallways, so a cross-wing tunnel can become available because wing B was
  mined while wing A — whose drawers did not change — never picks it up.

  It runs locally and, unlike the listing path, needs no daemon. Under
  daemon-strict with no ``--palace`` it **refuses** (exit 2, naming the daemon
  URL): rebuilding the local palace there would print +0/+0/+0 and exit 0, so
  an operator who ran it *because* the graph was stale would be told it is
  fresh. It takes ``mine_palace_lock`` — hallways are a whole-file
  load/modify/save that carries other wings forward from its own load, so a
  rebuild racing a drain mine silently drops one side's records, last
  ``os.replace`` winning. It opens the collection with ``create=False`` so a
  typo'd ``--palace`` cannot materialize an empty palace and then report
  success against it, and it normalizes the wing the way the miner does
  (``My-Project`` -> ``my_project``), since a raw slug matches no drawers and
  prints a confident +0.

  The three steps moved into ``miner.recompute_derived_graph``, which the
  post-mine block now calls too — one definition, so a fourth derived step
  cannot land in one caller and be forgotten in the other. Per-step fault
  tolerance lives there; failures come back keyed by step and each caller
  formats its own output.

  There is deliberately no ``--all``. A whole-palace sweep pays
  ``compute_hallways_for_wing``'s full load-and-rewrite of ``hallways.json``
  once per wing: extrapolated from a measured 396 MB point (load 3.1 s, dump
  8.4 s) to the 1.2 GB production file, ~44 s per wing and ~37 min across 50
  wings — recreating the problem this verb exists to fix. The flag is accepted
  and refused with that reason rather than left to a bare argparse error, and
  it becomes cheap once hallways leave the monolithic JSON (#442).

  *Tests:* 16 (test_cli_tunnels_rebuild)
  *Files:* `mempalace/cli.py`, `mempalace/miner.py`


### Changed


- **purge / prune / mined share one open-and-refuse sequence and one exit-code contract** ([`459efab`](https://github.com/techempower-org/mempalace/commit/459efab))
  `purge`, `prune` and `mined` each grew their own *resolve backend → gate
  the local precheck → open the drawers* sequence, across #418 and #459, one
  at a time. The policy was identical every time; only the refusal messages
  and the exit codes drifted:

      condition                 purge    prune    mined
      backend unresolvable        2        2        2
      no local database           0        0        2
      unreachable backend         1        1        2

  The codes were never a matter of taste. `cli.py` has carried a contract
  since #44 — 0 success, 1 no results, 2 palace unavailable, 64 bad args —
  and every row above is "palace unavailable", so every cell is 2. The two
  commands exiting **0** on a missing database were reporting a refusal as a
  success: the defect #418 and #459 removed from the prose, still alive in
  the exit status after both.

  `_open_drawers_or_refuse` now owns the sequence and returns
  `(collection, backend_name, target_label)`, so the target string stops
  being duplicated too; `cli.py` loses 140 lines and gains 54. `1` keeps
  meaning exactly what the contract says — the operation ran and selected
  nothing, which is purge's zero-match case and nothing else. Purge's
  post-open query and delete failures move 1 → 2 on the same reading, since
  an operation that could not complete against the palace did not "select
  nothing".

  The new tests are a TABLE across all three commands rather than nine
  hand-written cases, because the failure being prevented is divergence:
  adding a command without adding it to the table should be the visible
  omission. One superseded assertion turned out never to have tested what it
  claimed — `test_prune_json_reports_the_target` omitted the backend env, so
  it resolved chroma against a sidecar-only directory and asserted on the
  refusal payload while its name promised the success one. It passed for the
  wrong reason until this change made that refusal exit 2.

  *Tests:* 22 (test_cli_palace_exit_codes.py: palace-unavailable table x18, no-results x2, json envelope x2; plus 4 superseded assertions updated)
  *Files:* `mempalace/cli.py`


- **Fork-change entries split one-per-file; entry shas verified by ancestry and resolved after merge** ([`6da8775`](https://github.com/techempower-org/mempalace/commit/6da8775))
  Every PR in a wave inserted at the top of `entries:` in one
  `docs/fork-changes.yaml`, so every PR conflicted with every other one on that
  file plus the four artefacts rendered from it — measured across a 10-PR wave
  on 2026-09-10/11 with **zero** source conflicts, each merge forcing the rest
  through a full docs rebuild.

  Entries now live one per file in `docs/fork-changes/<date>-<id>.yaml`, loaded
  by `scripts/fork_changes.py` so the renderer, check-docs and
  maintain-fork-changes cannot drift on ordering or validation. Ordering is
  `seq` descending; a collision is harmless, because the conflict was never the
  number but a shared insertion line in a shared file. The README table is
  unnumbered (one new row used to renumber every row below it), and the
  committed test-count literal is gone — check-docs derives the count instead
  of asserting a number that every test-adding PR had to re-edit.

  Two correctness fixes ride along. `check-docs.sh` now requires each entry's
  commit to be an **ancestor** of HEAD, not merely to resolve: a rebase or
  squash merge rewrites the commit, the entry keeps the old sha, and
  `git cat-file -e` still succeeds on the dangling object — which is how 13
  entries came to reference commits unreachable from main while every check
  reported green. And `maintain-fork-changes.py` resolves `commit: HEAD` from
  the entry's `fork_pr` via the REST API instead of scanning nearby prose for
  any `#NN`; the old heuristic resolved 3 of 12 real cases and got all three
  wrong, one against an upstream issue number. Both passes now refuse ambiguity
  rather than guess, because an unresolved entry is visible while a confident
  wrong sha is not.

  *Tests:* 30 (test_fork_changes_loader x14, test_maintain_fork_changes x16)
  *Files:* `docs/fork-changes/`, `scripts/fork_changes.py`, `scripts/render-docs.py`, `scripts/maintain-fork-changes.py`, `scripts/check-docs.sh`


### Fixed


- **Entry shas resolve from the commit that added the entry file; strict check rejects an unresolved placeholder on main** ([`b9d168a`](https://github.com/techempower-org/mempalace/commit/b9d168a))
  Three gaps in the pipeline #480 introduced, each found by a different lane.

  **`commit: HEAD` could not be resolved from `fork_pr` alone.** A lane
  cannot know its own PR number while writing the entry — the same
  chicken-and-egg as the sha — so #480's own entry shipped with no
  `fork_pr` at all. Resolution is now primarily `git log --follow
  --diff-filter=A` over the entry's own file: the commit that ADDED it is
  the squash commit by construction, since the file arrives with the pull
  request. Deterministic, offline, needs nothing from the author, and
  immune to a squash subject reworded at merge time, which defeated 4 of
  the 27 cases in the #472 sweep. `fork_pr` becomes a cross-check — a
  disagreement refuses to resolve — and an unverifiable one is reported,
  since GitHub's next number is not predictable and a guess is a
  confidently wrong field.

  ⚠️ The mechanism is applied ONLY to an entry whose commit is literally
  `HEAD`. Every entry file predating the one-file-per-entry split was
  created by the split's own commit, so asking "what added this file"
  about an already-resolved entry returns the migration commit — it would
  rewrite 137 correct historical shas to one wrong value that is an
  ancestor of main, and would therefore pass the ancestry check forever.

  **check-docs caught a wrong sha but was blind to a missing one.** Eight
  entries carried `commit: HEAD` on main and step 2b saw none of them,
  because the enumeration skipped the placeholder before the ancestry
  predicate ever ran (and `git merge-base --is-ancestor HEAD HEAD` exits 0
  regardless). `--strict-resolved` / `STRICT_RESOLVED=1` now rejects the
  literal, wired to push-to-main only: a pull request legitimately carries
  `HEAD` because the commit it will name does not exist yet.

  **An unresolved entry rendered as a live link.**
  `https://github.com/techempower-org/mempalace/commit/HEAD` is a valid
  URL that resolves to whatever is at main's tip, so eight changelog links
  and seven README rows pointed at an unrelated commit while looking
  exactly like real references. They now render as plain text.

  *Tests:* 30 (TestResolveHeadByFileAdd x6, TestFileAddAgainstRealGit x4, TestIncludeHead x3, plus loader/renderer/resolver coverage)
  *Files:* `scripts/maintain-fork-changes.py`, `scripts/fork_changes.py`, `scripts/render-docs.py`, `scripts/check-docs.sh`, `.github/workflows/check-docs.yml`, `docs/fork-changes/README.md`


- **Wake-up L1 stops leading with harness prompt-echo, diff fragments and tool-call receipts** ([`6bdaade`](https://github.com/techempower-org/mempalace/commit/6bdaade))
  #436 taught L1 to skip diary checkpoints, session manifests and compaction
  summaries. None of those are what it actually led with. Measured on the live
  palace 2026-09-11: ``memorypalace`` spent **9 of its 16** story lines on a
  single code review — the prompt ("> Review this change for security
  vulnerabilities."), two scaffolding lines ("Changed files (you may Read
  these…", "Unified diff (only + lines are new):"), two "=== DIFF: …" headers,
  four hunk-body fragments and a truncated byte-string — and ``2g`` spent two of
  twelve on a SendMessage receipt and a quoted ``<teammate-message>``.

  This matters more since #458: post-compaction recovery injects L1 as the only
  context an agent gets back, so its first lines stopped being an annoyance you
  scroll past and became the whole inheritance.

  ``mempalace.exhaust`` is now the single definition, shared by wake-up L1 and
  the auto-query quality gate. The two had kept separate copies of the room set
  and the prefix tuple, which is why only one of them ever grew the prompt-echo
  prefixes (#445) and neither ever learned about diffs.

  The bias is one-directional, and two rules had to be narrowed to keep it. The
  predicate was run over all **1,134** live drawers in both wings and every
  single drop was read. A first version dropped any one-line quote under 200
  characters as prompt-echo — but the house style states a distilled lesson *as*
  a blockquote, so **eight real findings** went with it; the separator turned
  out to be formatting (markdown emphasis) rather than length. A first version
  also counted "-" lines as diff body, and every markdown bullet starts with
  "- ", so a CLAUDE.md chunk read as a patch; it counts "+" only now. Neither
  would have surfaced by reading the code — both needed the corpus, and the
  drop list rather than the pass rate was the instrument.

  A third narrowing came from review, and from a bigger instrument: a
  full-population audit over **168,390** drawers found **19** real findings
  still being dropped, every one a fenced block in which "+" is not a diff
  marker — AT-command responses (``+CREG: 0,1``) and struct offsets (``+0x40
  (64) LAC``), unavoidable in the 2g wing's reverse-engineering work. The
  diff-body rule now ignores "+" inside ``` fences, which rescues all 19 with no
  collateral; a "+"-ratio threshold was tested instead and rejected, because it
  rescues 191 drawers including genuine diff hunks. Fencing is the real
  separator: a patch body arrives raw from the harness, a human pastes machine
  output inside a fence.

  Scope of the numbers, because the first pass over-claimed: over the **L1
  candidate pool** that was audited by hand (1,134 drawers, 0.67% of the two
  wings) the filter drops 3.7% and loses no findings; across the full population
  it drops 12.24%. The sample is what missed the 19 — it contained zero
  instances of their shape. On the live L1 renderings, at least 5 of
  ``memorypalace``'s 15 story lines and 3 of ``2g``'s 12 are removed — a floor
  rather than an estimate, because L1 flattens newlines for display and the
  hunk-body rule needs real line starts, while in production the filter runs on
  the drawer before it is flattened.

  The budget is unchanged and pinned by a test: filtering happens before the
  top-N cut, so a stricter filter refills L1 from deeper in the pool instead of
  leaving it short — which would have quietly halved the very context #458
  exists to restore.

  *Tests:* 44 (test_exhaust_shapes) — every fixture verbatim from a live drawer, including the eight findings the first version ate, now the positive controls
  *Files:* `mempalace/exhaust.py`, `mempalace/layers.py`, `mempalace/auto_query/runner.py`


- **prune / status --json / compress / mined resolve the backend before any local-dir test, so a Postgres palace is no longer refused** ([`525c339`](https://github.com/techempower-org/mempalace/commit/525c339))
  #418 removed a local-directory precheck from `purge` and `sync`. The same
  check survived in two more places, so four more commands still refused a
  Postgres palace: `palace._open_collection_or_explain` — the shared "open it
  or explain why not" helper, whose State A (`not os.path.isdir`) and State B
  (`detect_backend_for_path() is None`) both ran before the backend was
  opened — and `cmd_prune` plus `cmd_mined`, which each carried their own
  `contains_palace_database` (a chroma-only `chroma.sqlite3` test) and a
  hardcoded `ChromaBackend`.

  Measured on a sidecar-only palace with `MEMPALACE_BACKEND=postgres` and a
  DSN pointing at a closed port, where a working command must fail with
  "connection refused": `prune --stale-days 99999` went from "No palace
  found", exit 0, to "connection refused", exit 1; `compress --dry-run`,
  `status --json` and `mined` likewise stopped asserting a missing database
  that was never supposed to be there. `status --json` still exits 2 — the
  palace genuinely is unavailable — but its hint now names the real reason.

  All of them resolve the backend first and run the directory states only for
  a local-mode store, keyed off `backend_stores_data_locally`. State B is
  gated rather than removed: its purpose is that some local backends create
  their DB file on first open, so probing one there would mutate the
  filesystem during what is meant to be a read-only inspection — a hazard
  that does not exist for a service-backed store, and a test asserts the
  opener is not called in that state so the protection cannot be lost
  quietly. Fixing the shared seam covered `_emit_local_status_json`,
  `cmd_compress`, miner status and searcher's local fallback at once.

  `prune` and `mined` additionally open through `palace.get_collection` (so
  neither rejects a local `sqlite_exact` palace for not being chroma) and
  name their target on every outcome — `Target: <palace> (<backend>)` in
  text, `palace` and `backend` keys in every `--json` payload including the
  error ones. `mined` was found by an AST audit of every `cmd_*` in review;
  its daemon-strict route hides the local path on a daemon host, so the
  refusal only surfaced with `--palace` or daemon-strict off. Both of its
  output paths now exit 2, because the `--json` path always did and one
  condition must not hand a text caller and a JSON caller different codes.

  One bug was introduced and caught while extracting `mined`'s sequence into
  a helper: the refusal renderer was chosen by whether the backend was known,
  so a connection error — which knows its backend — printed "No palace found
  at <dir>" and hid the real cause. A refusal naming the wrong reason is the
  same defect family, and the unit tests could not see it because the JSON
  payload carries the hint either way; the real-CLI probe against a closed
  port found it. The renderer is now an explicit argument with its own test.

  *Tests:* 21 (test_cli_precheck_postgres.py: TestOpenCollectionOrExplainResolvesBackendFirst x5, TestPruneOnServerBackend x6, TestMinedOnServerBackend x6, TestStatusJsonOnServerBackend x2, TestCompressOnServerBackend x1; plus 3 existing contract updates)
  *Files:* `mempalace/palace.py`, `mempalace/cli.py`


- **test_init's sys.path assertion resolves entries against cwd, so it stops failing in every linked worktree** ([`e4d52a3`](https://github.com/techempower-org/mempalace/commit/e4d52a3))
  `test_init_filters_sys_path_from_leaked_pythonpath` failed all five sentinel
  params in any linked worktree, so every lane in the 2026-09-10 drain wave ran
  the suite with it deselected and paid a false red before working that out.

  The behaviour under test was correct throughout; the assertion was not. It
  iterated `for p in sys.path if p`, excluding the empty string — and the empty
  string is the cwd marker `python -c` puts on the path, which is what actually
  resolves the child's import. Measured in both trees with PYTHONPATH set to
  the sentinel, as the test sets it: the child imports the tree it was launched
  from either way (`EMPTY_IN_PATH: True` in both), but `PARENT_ON_SYS_PATH` was
  True in the main tree and False from a worktree. The absolute-entry match
  succeeded in the main tree for an incidental reason — the shared venv's
  editable install adds exactly that directory to `sys.path` — so the green was
  measuring "is this the editable target?", not "did the filter over-strip?".
  From a worktree the editable entry points at the main tree instead, the
  absolute match fails, and the test reports an over-strip that never happened.

  Entries are now normalised with `os.path.abspath(p or os.curdir)` before
  comparison, which is faithful to the assertion's stated purpose — the package
  must stay importable, so its parent must survive on `sys.path` — because the
  cwd entry is how it stayed importable. It keeps its teeth: the assertion can
  only fail if the filter removed both the cwd marker and any absolute entry
  providing the package, which is exactly an over-strip, and a child that
  cannot import at all still trips the `returncode == 0` assertion first.

  `MEMPALACE_IMPORTED_FROM` is printed for diagnosis and deliberately not
  asserted on: which tree the child resolves depends on its cwd, and pinning
  that would re-introduce the coupling being removed.

  Verified both directions, since a fix that only passes where it already
  passed would be worthless: 8/8 from a linked worktree and 8/8 with cwd set to
  the main tree, against 5 failed / 3 passed for the old test from a worktree.
  The full suite now runs green from a worktree with no manual deselect.

  *Tests:* 0 new (repairs 5 existing params; the suite from a worktree goes 5 failed -> 0)
  *Files:* `tests/test_init.py`


### Performance


- **KG write-through commits once per batch instead of once per drawer** ([`41f1251`](https://github.com/techempower-org/mempalace/commit/41f1251))
  Measured on the palace host: a projects-mode mine wrote **4,832 drawers
  in 69 minutes (~1.2 drawers/s)** while ``pg_stat_activity`` showed one
  ``cypher('mempalace_kg', … MERGE (d:Drawer …`` statement per drawer, and
  after the tunnel recompute was removed a changed 4,627-line file still
  spent 4+ minutes in write-through after its 690 drawers were filed.

  The dominant cost was never the MERGEs — it was the commits.
  ``add_mention`` and ``_run_cypher`` default to ``commit=True``, so a
  1000-drawer batch with up to 100 entities each issued up to **100,000
  individual transaction commits**, each an fsync round trip on the
  connection holding the palace write lock.

  The machinery to avoid that already existed and was unused:
  ``kg.commit()`` is documented for bulk callers and ``backfill_age`` has
  used ``commit=False`` + one commit per batch since it shipped;
  ``kg_writethrough`` never passed ``commit`` at all. **The blocker was
  the contract**, not the KG layer — ``hook(drawer_id, document,
  metadata)`` is per-drawer, so no caller could know a batch existed.

  Stage A therefore adds the contract rather than touching the KG layer:
  ``PostgresCollection.set_kg_writethrough_batch(hook)`` receives every
  drawer in one call and takes precedence over the per-drawer hook (only
  one ever runs, so registering both cannot double-write the graph);
  ``make_age_batch_writethrough`` runs the same MENTIONS stage with
  ``commit=False`` and one ``kg.commit()``; and
  ``make_batch_writethrough_from_env`` wraps stages that have no batched
  form — today the extraction queue — rather than dropping them, so
  batching MENTIONS cannot silently disable the queue. Backends without
  the seam (chroma, sqlite) are untouched, and the daemon consumes it with
  no change of its own.

  Measured on a scratch AGE palace (200 drawers x 10 entities = 2,000
  mentions): per-drawer **3.86 s / 51.8 drawers/s / ~1,587 commits**;
  batched **0.91 s / 220.8 drawers/s / ~9 commits** — **4.3x faster, ~175x
  fewer commits**. Both arms wrote exactly 2,000 edges with zero
  rollbacks, which is what makes the comparison valid; the benchmark exits
  non-zero if they ever diverge. The scratch graph starts empty while
  production holds 1.4M entities, so this isolates the *commit* cost —
  MERGE cost at scale is stage B's target.

  Failure posture is **narrowed**, and stated precisely because an earlier
  draft overstated it: a failing extractor skips its drawer and a failing
  commit is logged rather than raised, but a failing ``add_mention`` does
  **not** cost only itself. ``_run_cypher`` routes through
  ``_with_conn_retry``, which calls ``_rollback_quietly()`` on a
  statement-level DB error, and under ``commit=False`` that discards every
  mention pending in the batch. The drawers are untouched — they committed
  before the hook ran — and the lost edges are recoverable with
  ``backfill_age``. Per-mention SAVEPOINT would restore isolation but was
  measured at **3.0x** the cost of the bare statements (1000 MERGEs:
  0.50 s plain, 1.51 s with SAVEPOINT+RELEASE), which would cut the 4.3x
  win to ~1.4x; filed as stage A2
  (techempower-org/palace-daemon#282) with a per-*drawer* savepoint named
  as the better point on that curve.

  Stages B (dedup entity MERGEs within a batch) and C (UNWIND, pending a
  probe of AGE 1.6.0's dialect — ``add_mention``'s docstring already
  documents three gaps) remain design only.

  *Tests:* 21 (test_kg_writethrough_batch — incl. one commit per batch, commits flat across batch size, the rollback-discards-the-batch property, and a write-through-off control)
  *Files:* `mempalace/kg_writethrough.py`, `mempalace/backends/postgres.py`, `mempalace/palace.py`, `scripts/bench_kg_writethrough.py`, `tests/test_kg_writethrough_batch.py`


- **Batch tunnel persistence — a 2,000-tunnel rebuild goes from 37.9 s to 0.08 s** ([`6f328ca`](https://github.com/techempower-org/mempalace/commit/6f328ca))
  ``create_tunnel`` did a full ``_load_tunnels`` **and** a full atomic
  ``_save_tunnels`` on every call, and it is called from inside two loops —
  the per-entity loop in ``entity_tunnels_for_wing`` and the per-wing loop in
  ``compute_topic_tunnels``. N tunnels therefore cost N loads and N rewrites,
  with the per-tunnel cost rising linearly with what was already on disk.
  Measured on a throwaway palace: 100 tunnels 0.61 s, 500 3.97 s, 1,000
  11.54 s, 2,000 **37.87 s** — O(n²), extrapolating to ~16 min at 10K tunnels,
  which is the 29-minute mine reported on #474.

  The file was **837 KB at 2,000 tunnels**. This was never a big-file problem,
  and the 993 MB ``hallways.json`` named in that issue is a red herring for
  this cost: a 900K-record/396 MB hallways file parses in 3.1 s and writes in
  8.4 s, about 37 s per mine at production size.

  ``create_tunnels`` does one load and one save for a whole batch; the same
  benchmark now completes 2,000 tunnels in **0.08 s**, and the curve is linear
  — each block costs in proportion to its own size rather than to what is
  already stored. ``create_tunnel`` is public API with callers outside those
  loops, so its per-call semantics are deliberately unchanged: it is now a
  one-element batch, and a control in the same run shows 500 one-at-a-time
  calls still costing 3.77 s (was 3.97 s).

  Two smaller per-call costs go with it. The dedupe was a linear rescan of the
  whole tunnel list per call — reusing it inside a batch would have traded one
  quadratic term for another, so it is an O(1) id index built once — and
  ``kind="explicit"`` room validation opened a collection per call, now once
  per batch and **before** the lock, so a rejected batch cannot half-write.
  Undirected identity, create-or-refresh (``created_at`` kept,
  ``updated_at`` stamped), L7 dynamics preservation and deterministic
  ordering all hold inside a batch, pinned by an equivalence test that runs the
  same specs through both routes into separate palaces and requires identical
  files.

  *Tests:* 10 (test_palace_graph_batch_tunnels)
  *Files:* `mempalace/palace_graph.py`


- **Hallways move from a 1 GB monolithic JSON file to an opt-in postgres table** ([`71f4e31`](https://github.com/techempower-org/mempalace/commit/71f4e31))
  ``hallways.json`` on the production palace host grows fast enough that
  any single figure is stale on arrival: 479 MB early in the evening,
  **1,041,537,215 B / ~797K records / 21 wings** at 20:03, and
  **1,142,562,893 B / 1,903,306 records / 50 wings** measured read-only a
  few hours later. A duplication hypothesis was tested and refuted —
  record count, distinct ids and distinct (wing, sorted-pair) tuples agree
  exactly at 1,903,306 — so the growth is new wings plus n(n−1)/2 pair
  combinatorics, not a writer bug.

  Every hallway operation loaded and JSON-parsed the whole file, so the
  ``wing`` argument bought nothing: ``list_hallways(wing)`` filtered in
  Python after a full load, ``compute_hallways_for_wing`` paid the same
  load to recover four dynamics fields per pair, and
  ``_compute_entity_tunnels_for_wing`` loaded it a *second* time through
  ``list_hallways`` — two parsed copies live at once, which is where a
  mine subprocess's 1.6–4.1 GB RSS came from. At production scale that is
  **~37 s of JSON I/O per mine**. The daemon could not fast-intercept the
  tool at all (palace-daemon#255): it runs under a deliberate 2 GB cgroup
  cap already at 98.4%, and the call was never fired at production
  because the plausible outcome was the first OOM kill.

  **What this does not fix, stated because an earlier draft claimed it
  did:** the 29 minutes #442 reports for a 31-file memory sweep is not the
  hallway load. It is ``create_tunnel`` calling ``_load_tunnels`` + atomic
  ``_save_tunnels`` on every call from inside a loop (``palace_graph.py``
  :840/:861, called at :1145 and :1278) — O(n²) in the tunnel count,
  against a tunnels.json that is only 837 KB at 2000 tunnels. The sweep's
  own open file was ``tunnels.json.tmp``, which said so. A memory sweep
  still takes ~29 minutes after this lands; that fix is separate.

  A new ``hallway_store`` puts the records in ``mempalace_hallways`` with
  a ``(wing, co_occurrence_count DESC)`` index, so reads, the dynamics
  lookup and the per-mine write are all proportional to the wing rather
  than to the palace. Named columns carry what is queried; ``dynamics``
  and ``extra`` jsonb carry the rest so a record round-trips losslessly
  and a newer writer's fields are not truncated by an older reader.
  Timestamps stay ``text`` rather than ``timestamptz`` on purpose — the
  records hold ISO-8601 strings, and a timestamp type would normalize
  offsets and sub-second precision, i.e. rewrite the user's data to say
  something slightly different. Writes scrub NUL and lone surrogates
  through the backend's own scrubber (#411): entity names are
  transcript-derived, so one stray byte would otherwise abort an
  800K-record import. Wing matching stays exact string equality, as the
  JSON path had it — normalizing would be an improvement *and* a
  behaviour change, and a storage move is the wrong place to make one
  silently.

  Two durability properties the review insisted on, both of which the
  JSON path had for free and a naive port would have dropped:
  ``replace_wing`` runs its DELETE + N INSERTs in **one transaction** (the
  JSON path's temp-file + ``os.replace`` made a half-written wing
  unreachable; N+1 autocommit statements would not), and the streaming
  reader **raises on an unterminated array** rather than reporting a
  truncated file as complete — which, combined with the resume state,
  would otherwise have recorded a short read as the finished total. Reads
  against a table the migration has not created yet return empty and name
  the migration once, rather than an opaque error or a bare ``[]``
  indistinguishable from an empty store.

  ``python -m mempalace.migrate_hallways`` imports the legacy file —
  idempotent (upsert by id), resumable (and it *refuses* to resume when
  the source size or mtime changed, since the saved position is an
  ordinal into that file's record sequence), and with a ``--dry-run``
  that needs no configured store, because a rehearsal must not be harder
  to run than the thing it de-risks. The reader streams with
  ``json.JSONDecoder.raw_decode`` over a sliding buffer rather than
  adding a parser dependency. Measured on a synthetic 201 MB /
  400K-record file: ``json.load`` took **1,072 MB peak RSS / 2.28 s**, the
  streaming reader **31 MB / 1.92 s** — 34x less memory and slightly
  faster. The shipped reader then parsed the **live 1.14 GB production
  file** end to end — 1,903,306 records, 27.2 s, 42 MB peak, no
  exception, read-only — which is the migration's positive control
  against real data rather than synthetic.

  The dry run reports an entity-class breakdown and filters nothing. Of
  154,692 distinct entities only 12,484 (8%) are word-shaped, while
  identifier, path, url and template shapes are 47% — the first record in
  the file links ``${this.baseUrl}/health``. Whether that belongs in the
  palace is a judgement about the corpus, not about storage, and a silent
  filter would be an irreversible edit made by the tool that was only
  asked to move the data. The table makes those rows cheap to hold and
  cheap to query, so filtering stays open after the import.

  **JSON stays the default.** The ``hallway_backend`` flag
  (``MEMPALACE_HALLWAY_BACKEND``) opts in; the production cutover is a
  separate deliberate step after the import is verified. A postgres
  selection with no DSN falls back to JSON with a warning rather than
  raising, because an empty store reads as "this wing has no hallways",
  which is worse than slow. All 110 pre-existing hallway tests pass
  unchanged.

  *Tests:* 61 (test_hallway_store 24, test_hallways_store_routing 9, test_migrate_hallways 28)
  *Files:* `mempalace/hallway_store.py`, `mempalace/migrate_hallways.py`, `mempalace/hallways.py`, `mempalace/config.py`, `tests/test_hallway_store.py`, `tests/test_hallways_store_routing.py`, `tests/test_migrate_hallways.py`


## [2026-09-10]


### Added


- **README install path documents putting the mempalace-mcp bridge on PATH** ([`933602e`](https://github.com/techempower-org/mempalace/commit/933602e))
  The install path never said to make the ``mempalace-mcp`` console script
  resolvable; the wrapper was documented only in
  ``docs/integrations/opencode.md`` and ``docs/RELEASING.md``, neither of
  which a new install reads. That omission *was* the incident: every plugin
  manifest declares the MCP server as the bare command ``mempalace-mcp``, a
  GUI-launched editor does not inherit the shell PATH that has the project
  venv active, and the result was ``Executable not found in $PATH:
  mempalace-mcp`` across the fleet — quiet for days, because the search tool
  is rarely called directly and nothing surfaces the failure until someone
  asks the palace a question and gets nothing back.

  The new section documents both shapes: a symlink to
  ``.venv/bin/mempalace-mcp`` for a plain install, and one to
  palace-daemon's ``mempalace-mcp-wrapper.sh`` for a daemon-fronted install
  (it sources the daemon URL and API key from
  ``~/.config/palace-daemon/env`` and ``exec``s the bridge, keeping the key
  out of both the shell rc and the editor's config file). It points at
  ``mempalace doctor``, whose first check is
  ``shutil.which("mempalace-mcp")`` at error level.

  *Files:* `README.md`, `website/public/llms-full.txt`


- **Checkpoint drawers carry the session id, not just the diary entry; session_id is validated** ([`1a54838`](https://github.com/techempower-org/mempalace/commit/1a54838))
  The earlier pass forwarded a checkpoint's ``session_id`` to
  ``tool_diary_write`` and declared it in the ``mempalace_checkpoint`` and
  ``mempalace_diary_write`` schemas, but ``tool_add_drawer`` had no such
  parameter — so the batch a checkpoint summarized stayed unlinked from its
  own summary, and only the summary could be recovered by session.
  ``tool_add_drawer`` now accepts ``session_id`` and stores it in the drawer
  metadata; ``tool_checkpoint`` resolves the diary's id once and attaches it
  to every drawer it files as well as to the diary entry; and
  ``mempalace_add_drawer`` declares the field. The declaration is
  load-bearing rather than cosmetic: ``handle_request`` rejects undeclared
  parameters outright (measured with the entry removed: ``-32602 Unknown
  parameter 'session_id' for tool mempalace_add_drawer``), so an undeclared
  parameter is unreachable over MCP — the same write-only dead slot the
  issue was filed about.

  ``session_id`` is validated rather than free-form, which the issue raised
  as a deliberate decision. ``sanitize_session_id`` mirrors the charset the
  live Stop/PreCompact hook already applies
  (``palace-daemon/clients/hook.py::_sanitize_session_id``), because that
  hook is the writer which populates the field in practice and a second,
  different rule would give an indexed key two shapes depending on which
  side normalised it. It strips rather than raises: ``session_id`` is a
  passenger on write paths whose job is to not lose a memory, so a
  malformed id degrades to unattributed and never fails the write. When
  nothing usable survives, the key is omitted rather than stored as a
  placeholder — an absent key is honest, while a synthetic ``"unknown"``
  would pool unrelated sessions under one name. The sanitizer also refuses
  the literal ``"unknown"``: the hook's own fallback is ``return sanitized
  or "unknown"``, so mirroring its charset without mirroring that fallback
  would have stored someone else's placeholder as a real id — the same
  pooling harm, reintroduced from the writer's side. Existing drawers are
  untouched and not backfilled, so a session-scoped query returns nothing
  for sessions predating the change.

  *Tests:* 31 (TestCheckpointDrawerSessionId x5, TestSessionIdSanitization x17, TestSessionIdReachableOverMcp x2, TestUnknownPlaceholderRejected x7)
  *Files:* `mempalace/config.py`, `mempalace/mcp_server.py`, `tests/test_checkpoint_session_id.py`


- **Auto-query recognizes a session-resumption ask ("where were we", "catch me up") in both the shell pre-filter and the signal set** ([`4c9f69b`](https://github.com/techempower-org/mempalace/commit/4c9f69b))
  Measured on ``main`` 2026-09-10, turn 5, wing ``memorypalace`` with
  recent drawers: every way a person asks to be picked back up scored
  **zero** and fired nothing — "where were we", "what were we doing",
  "pick up where we left off", "what's the team status", "catch me up",
  "what was I doing". ``_check_resumption`` was purely positional (turn 1
  + known wing + recent drawers), so the case that matters most — someone
  asking mid-session, typically right after a compaction — carried no
  signal on any turn. The fix has to move in two layers: **13 of 17**
  resumption prompts were dropped by the hook's shell pre-filter before
  Python ran, so the Python-side signal alone would never have fired in
  production; the pre-filter is documented as a superset of the signal set
  and is one again, pinned by a test that greps each prompt through the
  patterns read straight out of the hook. An explicit resumption ask
  routes to a wing-scoped ``mempalace_search``, not to
  ``mempalace_diary_read`` — the diary is the palace's own AUTO-SAVE
  bookkeeping, which the quality gate already classifies as exhaust (#429,
  #436), and returning it to someone asking "where were we" is how agents
  learned to ignore the palace. The phrase is subtracted from the query
  first, so "where were we on the pgvector cutover" searches the cutover
  (measured live: 5 hits above the 0.50 floor, best 0.642, the cutover
  runbook at rank 2, against nothing at all on ``main``). One surviving
  word is a topic, not noise — the names people resume on are usually
  single tokens, a wing (``2g``), an issue (``#449``), a component
  (``pgvector``) — so only an empty remainder falls back to the wing's
  decision-shaped content instead of searching the question. Positional turn-1 resumption
  still reads the diary. The decision log records the matched phrase so a
  fired resumption says which half it came from.

  *Tests:* 54 (test_auto_query_resumption)
  *Files:* `mempalace/auto_query/signals.py`, `mempalace/auto_query/router.py`, `mempalace/auto_query/__init__.py`, `mempalace/auto_query/runner.py`, `hooks/palace-auto-query.sh`


- **Every search hit carries source_kind (+ staleness when decidable) and the CLI renders the caveat** ([`726fa97`](https://github.com/techempower-org/mempalace/commit/726fa97))
  A palace search returns the *indexed copy* of whatever was mined, and
  transcripts are the only thing mined continuously (the Stop / PreCompact
  hooks); curated project documents are re-indexed only by a manual
  ``mempalace mine``. So the copy that comes back for a project fact is
  usually a session transcript quoting a claim, never the document that
  later corrected it — and nothing on the hit said which of the two the
  reader was holding. Measured: ``2g/CLAUDE.md`` gained a
  ``FIVE HANDSETS REFUSE THIS NETWORK`` headline on 2026-09-03 and a
  REFUTED banner on 2026-09-05, while the indexed card is dated 2026-09-01
  and contains neither; a wing-wide keyword query at limit 40 returned 21
  hits (20 ``.jsonl``, 1 diary, 0 ``CLAUDE.md``). Two peer sessions read
  the transcript copy as current.

  New ``mempalace/provenance.py`` classifies each hit as
  ``transcript`` / ``memory`` / ``diary`` / ``file`` / ``unknown`` and,
  when the source is an absolute path that exists locally, whether the
  file has been modified since it was indexed. ``source_stale`` returns
  ``None`` for undecidable — a daemon hit carries a basename only, so it
  can never be located — and that is explicitly not a denial of
  staleness. ``annotate()`` stamps the fields at every result-assembly
  site: the CLI's fast / hybrid / MCP-envelope routes and all three
  ``searcher`` sites, so MCP ``mempalace_search`` carries them from the
  daemon host too. ``--format table`` prints the caveat under each hit,
  ``compact`` tags it with the source shape, and the header says so when
  nothing curated matched at all.

  The staleness CAVEAT is deliberately not rendered for transcripts, only
  the field. Measured over 48 production transcript hits: 15 stale, 21
  not, 12 undecidable — but a live session's transcript is appended to
  continuously, so any wing with an open session reads stale and the note
  would fire constantly while saying nothing the transcript caveat
  already says. Staleness is the signal that matters for a curated
  document, which is the #451 case: a project ``CLAUDE.md`` that grew a
  REFUTED banner after its drawer was indexed.
  ``auto_query.runner._is_curated`` now delegates to the same predicate,
  so the ranking that prefers curated hits and the caveat the CLI prints
  cannot disagree about which hits are curated.

  *Tests:* 65 (test_provenance x52, test_cli_daemon TestCmdSearchProvenance x12, test_hnsw_capacity provenance x1)
  *Files:* `mempalace/provenance.py`, `mempalace/cli.py`, `mempalace/searcher.py`, `mempalace/auto_query/runner.py`


- **mempalace mine <file> --mode projects — targeted re-index of one curated document** ([`180d8eb`](https://github.com/techempower-org/mempalace/commit/180d8eb))
  Projects mode required a directory, so refreshing one edited ``CLAUDE.md``
  meant re-mining the whole tree and holding the palace write lock for as
  long as that takes (the ``2g`` corpus that surfaced this is 111 MB). The
  measured consequence: palace search kept returning the *transcript* copy
  of a claim that ``2g/CLAUDE.md`` had since refuted. The indexed copy of
  the card was filed 2026-09-01T14:13; the claim landed in the file on 09-03
  and the REFUTED banner on 09-05, so the indexed chunk contained neither.
  Transcripts are mined continuously by the Stop/PreCompact hooks; curated
  project docs are mined only by a manual whole-directory run nobody makes.
  A path naming a regular file now mines exactly that file, as part of its
  project: the root is the nearest ancestor carrying ``.git`` /
  ``mempalace.yaml`` (``resolve_project_root``), which supplies the wing and
  the relative path room detection keys off — so ``~/Projects/2g/CLAUDE.md``
  is wing ``2g``. The file's existing drawers are REPLACED rather than
  duplicated (``process_file`` already deletes by absolute ``source_file``;
  the single-file path returns the same resolved absolute path a directory
  walk produces, so the delete finds them), and the stored-mtime skip still
  applies, so re-queuing an unchanged file costs nothing.
  ``scan_project``'s per-file gate is extracted to
  ``file_passes_scan_gates``; ``scan_single_file`` applies the identical
  gates without the walk, so there is no second filtering policy to drift.
  The one deliberate difference: a rejection of a file the operator named BY
  NAME explains itself on stderr, where the tree walk stays silent. A
  ``.jsonl`` handed to projects mode is now an explicit exit-2 error naming
  ``--mode convos`` instead of a silent no-op.

  *Tests:* 36 (test_miner_single_file x24, test_cli_mine_single_file x12)
  *Files:* `mempalace/miner.py`, `mempalace/cli.py`


### Changed


- **Legacy `hallways` delegates to `hallway list`; both surfaces share one limit rule** ([`a404d10`](https://github.com/techempower-org/mempalace/commit/a404d10))
  The earlier deprecation pass gave the legacy plural verb a stderr notice
  and taught it to honour ``--json``, but left it on its own fetch path, so
  four of the five rows in the issue's comparison table were still open:
  no daemon routing whatever ``PALACE_DAEMON_URL`` said, ``args.wing``
  passed raw to ``list_hallways`` rather than through the sanitizing
  ``mempalace_list_hallways`` tool, a co-occurrence sort with no tiebreak
  (equal-count rows swapped places between runs), and label-only output.
  ``cmd_hallways`` now prints the notice and delegates its whole body to
  ``cmd_hallway_list``, closing all four at once and leaving one
  hallway-listing path instead of two divergent ones. The JSON payload
  carries a ``deprecated`` marker; the notice stays off the ``--json``
  surface so nothing has to parse stderr.

  Collapsing the paths surfaced two ``--limit`` defects, both preconditions
  for the delegation. ``hallway list --json`` accepted ``--limit`` and
  ignored it, returning the full list — the same silently-dropped-flag
  defect the issue was filed about, one verb over (measured: ``--limit 1``
  over a 2-row fixture returned 2). And ``max(0, limit)`` folded a negative
  limit into the documented ``0 = all`` sentinel, so ``--limit -1`` printed
  the entire graph instead of nothing. Both surfaces now share
  ``_hallway_limit`` / ``_hallway_shown``: ``0`` means all, a negative limit
  means none, and ``total`` keeps reporting the unsliced count so a scripted
  caller can tell the list was truncated.

  *Tests:* 22 (TestLegacyHallwaysAlias x13, test_cli_hallways x9)
  *Files:* `mempalace/cli.py`, `tests/test_cli_hallways.py`, `tests/test_cli_read_family.py`


### Fixed


- **Curated hits order above the transcripts that quote them; diary hits say they have no source** ([`7df8dee`](https://github.com/techempower-org/mempalace/commit/7df8dee))
  A paraphrased question ranked session transcripts above the curated card
  that answers it, so a reader at the default limit never reached the
  correction. Measured on production (wing ``2g``, limit 20): the
  ``CLAUDE.md`` chunk carrying the REFUTED banner came back at rank 13 on
  ``bm25-fast`` and 14 on hybrid while a transcript quoting the same claim sat
  at rank 1 — the class the reporting librarian named **FAIL-D**: right file,
  right chunk, right markers, ranked below the cut. Its sibling: palace diary
  summaries ranked first with no citable source at all.

  New ``mempalace/result_ordering.py`` raises each hit to the earliest
  position it has EARNED — the topmost hit it directly duplicates — searching
  back no further than the nearest earlier hit it does not outrank by kind
  (curated document, then transcript, then diary). Near-duplicate is the
  overlap coefficient over word 3-grams at 0.35, chosen by measurement over
  134 cross-kind pairs: bare token overlap is 0.63 even for merely same-topic
  chunks, 3-gram Jaccard peaks at 0.16 for TRUE quoting pairs, and 3-gram
  overlap gives 0.373/0.473/0.491 for the genuine buried-card pairs against
  <= 0.323 for same-topic non-quoting pairs. A transcript quotes a card and
  surrounds it with conversation, so the two differ wildly in length: overlap
  asks "is most of the shorter inside the longer", which is the real question,
  while Jaccard is punished by exactly the conversation that makes a quote a
  quote.

  Two bounds, both found by review rather than by design, and each needing a
  case the original tests did not contain. Grouping by connected component
  makes near-duplicate transitive, so a chain A~B~C let A clear C with no
  shared 3-gram — that needs three hits, and every test used two. Testing rank
  only against the hit earned FROM let a hit sail past one it duplicates and
  does NOT outrank on the way, demoting a curated card below a transcript
  quoting it — that needs one hit duplicating two others of different kinds,
  which nothing covered. Both are now tests, alongside property tests over
  4,000 randomised three-kind inputs each for idempotence and for the bound as
  a pairwise invariant. Passes repeat until the order settles because a single
  pass is not idempotent; exhausting the pass cap is logged rather than
  swallowed, since an under-settled order is otherwise indistinguishable from
  a settled one.

  Reordering can only promote a hit the ranker actually returned, so when
  nothing curated came back at all exactly one wider fetch is made (2x the
  limit, capped at 40) before reordering and truncating to the requested
  limit. The common case makes no extra call: this wave is cutting daemon
  load, so the round trip is spent only where the search is broken.

  Applied to the CLI's bm25-fast, hybrid and MCP-envelope routes and to
  ``searcher.search_memories``. Verified drift-free on production — one fetch,
  ranks recorded, the reorder applied to a copy of that same response, because
  a re-mine moved curated ranks repeatedly during the session and a
  two-process before/after credited the corpus's work to the code. Diary hits
  now render "palace diary summary — no source file" and sort below curated
  hits.

  *Tests:* 47 new (test_result_ordering x35 incl. the transitivity triple, the pass-what-you-outrank repro, the stabilise-cap pin and property tests for idempotence and the bound over 4,000 randomised three-kind inputs each; test_cli_daemon route-ordering + conditional widen + diary tag x10; test_provenance diary note x2)
  *Files:* `mempalace/result_ordering.py`, `mempalace/cli.py`, `mempalace/searcher.py`, `mempalace/provenance.py`


- **Postgres backend embeds through get_embedding_function() instead of rebuilding an ONNX session per call** ([`4975b0a`](https://github.com/techempower-org/mempalace/commit/4975b0a))
  ``backends/postgres.py::_embed`` constructed its own
  ``DefaultEmbeddingFunction`` and never called
  ``mempalace.embedding.get_embedding_function()``. Every embedding-layer
  improvement in the project lands inside that resolver, so this backend
  silently missed all of them — three defects compounding in one eight-line
  function.

  ``MEMPALACE_EMBEDDING_MODEL`` was ignored on this backend's write and
  query paths: the config layer resolved correctly, but ``_embed`` never
  asked, so a configured remote embedding server served **9 texts in 18.3
  hours** of near-continuous mining while a local CPU embedder did the
  work. The ORT ``intra_op_num_threads`` cap (#1068) is wired up only
  inside the resolver, so this path spawned the ~47-thread pool that fix
  exists to prevent — daemon CPU averaged 210-265% over 18 hours, sampled
  at 2550% mid-mine on a 48-core host. And in chromadb 1.5.9
  ``DefaultEmbeddingFunction`` is not ``ONNXMiniLM_L6_V2``: its whole
  ``__call__`` is ``return ONNXMiniLM_L6_V2()(input)`` and ``.model`` is a
  per-*instance* ``cached_property``, so the module-global cached an object
  holding no model and every call rebuilt the entire ONNX session —
  0.706s / 0.711s / 0.713s across three identical calls, perfectly flat,
  against 1.257s / 0.532s / 0.539s for a genuinely reused instance. At
  ``DRAWER_UPSERT_BATCH_SIZE = 1000`` that is one session rebuild per 1000
  chunks. Per-batch embed time after delegating: **0.706s → 0.016s**.

  Default behaviour is unchanged — with no embedding configuration set the
  resolver still returns a local ONNX MiniLM embedder and adds no
  dependency. The ``requires_explicit_embeddings`` capability was
  deliberately *not* declared: it only takes effect at
  ``palace.get_collection()``, which ``mcp_server._get_collection_postgres``
  and ``convo_miner.mine_sessions`` both bypass, so it would break the MCP
  server and the miner while delegation inside ``_embed`` fixes every route.
  Routing through the resolver does make one new failure mode reachable —
  a configured model of a width the ``vector(384)`` column cannot take — so
  ``_warn_on_dimension_mismatch`` names the model, the produced width and
  the column width once; postgres stays the authority on the write. The
  remaining same-width gap (this is the only vector backend with no stored
  embedder identity) is tracked in #468.

  *Tests:* 6 (test_postgres_embedding_resolver: embedder constructed once across three embeds, DefaultEmbeddingFunction never constructed, configured EF is the one that runs, plain Python floats, empty batch loads no model, dimension mismatch named once)
  *Files:* `mempalace/backends/postgres.py`, `tests/test_postgres_embedding_resolver.py`


- **Cached postgres connection reconnects once after a server-side disconnect instead of raising raw** ([`d8564fc`](https://github.com/techempower-org/mempalace/commit/d8564fc))
  After any server-side disconnect — a DB restart, a
  ``pg_terminate_backend``, or the ``idle_session_timeout = 10min`` set on
  the production palace DB after the 2026-08-07 incident — the *first* call
  on an unguarded cached-connection path raised raw and surfaced as a 500;
  the call after that healed. Verified live on the prod daemon 2026-08-08,
  and observed during the outage itself on ``count()`` → ``tool_status``
  and on ``graph_stats``.

  psycopg's ``.closed`` is a client-side flag updated only on I/O, so it
  stays ``False`` after a server-side kill and ``_get_conn()`` hands the
  dead connection straight back; the statement that runs on it is what
  discovers the socket is gone (``closed`` and ``broken`` both flip only
  *after* the failed query).

  Fixed at the seam rather than per call site: every statement on the
  cached connection now goes through ``_cursor()``, a ``_RetryingCursor``
  that classifies the failure and — only for a connection-class error —
  drops the socket, reconnects and re-runs once. Statement errors (a bad
  query, a ``statement_timeout``) are re-raised untouched and do not churn
  the connection. The retry is safe because of an invariant, not because
  of the driver: a connection error does *not* mean the statement never
  ran — this connection is ``autocommit``, so the socket can die after the
  server committed and before the acknowledgement arrives — but every
  statement routed through the seam is idempotent (``ON CONFLICT`` upserts,
  keyed ``DELETE``/``UPDATE``, a jsonb merge that is a fixed point, and
  reads). The docstring states that as a requirement for anything new
  routed through ``_cursor()``, and records the one exception: the bare
  ``CREATE TABLE``/``CREATE INDEX`` in ``_create_table`` are guarded by
  ``_table_exists()`` rather than ``IF NOT EXISTS``, so a disconnect in the
  ambiguous window during first creation fails loudly on the retry rather
  than silently. Reconnecting through
  ``_get_conn()`` also re-applies the session GUCs — a hand-rolled
  reconnect that dropped ``hnsw.iterative_scan`` (#446) would have turned
  wing-scoped search silently back into zero rows, so a test pins it.
  ``_drop_conn()`` closes the dead socket rather than abandoning it: two
  forever-cached idle connections are what pinned a smart shutdown open
  for 37.5 hours.

  *Tests:* 7 (test_postgres_reconnect: count + get survive a kill, dead socket closed not leaked, statement error re-raised without reconnecting, exactly one retry, message-based classification, session settings re-applied)
  *Files:* `mempalace/backends/postgres.py`, `tests/test_postgres_reconnect.py`


- **`mempalace replay` asks the daemon to queue each mine instead of waiting on the palace write lock** ([`823547f`](https://github.com/techempower-org/mempalace/commit/823547f))
  ``hooks_cli._post_daemon_mine`` has sent ``"background": true`` since
  #433 and gets a 202 in ~2.5 ms. ``cli._post_daemon_mine_cli`` — a
  separate copy of the same request builder — was never updated, so
  everything routed through it asked the daemon to run the mine inline
  and waited for a gap in the palace write lock. Since
  ``pending_queue.replay(post)`` archives an entry only when ``post``
  returns True, ``mempalace replay`` inherited that wait: measured
  2026-09-10 under normal checkpoint load, 120 s of runtime drained
  **one** request (34 → 33) while the daemon's own mine queue sat at
  142-207 entries with its drainer holding the flock. The queue the flag
  exists to unblock was blocked by the flag's absence.

  ``_post_daemon_mine_cli`` now takes a keyword-only ``background`` and
  always puts the key on the wire, false included — the daemon's field
  defaults to ``False``, so an omitted key and an explicit false behave
  identically there, which is precisely why the omission survived from
  #433 unnoticed. ``replay`` passes ``True``; success there means the
  daemon holds the request in its durable pending-mines queue rather than
  that the mine has finished, which is the right contract for a hand-off
  and is stated in the docstring. A queued 202 already reached the
  success path (``urlopen`` raises only on >= 400); what it lacked was
  being read, so the daemon's ``systemMessage`` is printed instead of raw
  JSON and the line reads "queued" rather than "accepted". ``--background``
  now applies to the palace-daemon route as well as the local job queue —
  both mean "do not wait" — and errors only when neither route applies. A
  daemon predating the field ignores it and blocks as before.

  The daemon-strict call site is also where #455 put
  ``_derive_daemon_mine_wing``, so the two changes met on one line in a
  rebase. Resolving toward either side alone is silent — the tree is
  clean and the resolver's own tests pass — and taking this side would
  have reverted #455, filing a single mined file under a wing named for
  the file (``claude_md``) instead of its project. Three tests in
  ``tests/test_cli_mine_single_file.py`` now pin the interaction: the
  wing refusal fires with ``background`` set, and a queued mine still
  derives the project's wing.

  *Tests:* 13 (test_cli_daemon: TestPostDaemonMineCliBackground x5, TestCmdMineBackgroundFlag x4; test_pending_queue: replay-requests-background, replay-drains-against-background-only-daemon; test_cli_mine_single_file: background x wing-derivation x3)
  *Files:* `mempalace/cli.py`


- **purge/sync work on Postgres palaces, and a zero-match purge no longer looks like a success** ([`1ff23c5`](https://github.com/techempower-org/mempalace/commit/1ff23c5))
  ``purge`` and ``sync`` checked the palace directory for a database file
  *before* resolving the backend. A Postgres palace has none by design --
  the directory holds only sidecars (``dsn.env``, ``hallways.json``,
  ``tunnels.json``, ``locks/``, ``wal/``) and ``PostgresBackend.detect()``
  returns ``False`` unconditionally -- so both refused with "No palace
  found at <dir>", leaving no working bulk delete on a Postgres
  deployment at all: only ``drawer delete <id>``, one at a time,
  irreversible. ``sync --dry-run`` could not even preview. Measured on a
  sidecar-only palace with ``MEMPALACE_BACKEND=postgres`` and a DSN
  pointing at a closed port: before, "No palace found" / "has no backend
  database yet", exit 0; after, "connection refused", exit 1 -- the
  commands now reach the backend and fail only on the dead connection.
  Both now resolve the backend first and skip the directory precheck for
  a service-backed store, keyed off the ``local_mode``/``server_mode``
  capability token every backend already declares
  (``palace.backend_stores_data_locally``); ``purge`` opens through
  ``palace.get_collection`` instead of hardcoding ChromaBackend.

  Same defect's second half: a zero-match purge printed a one-line notice
  and exited 0, the shape of a success. Run from a client whose local
  palace was not the one holding the drawers, the two were
  indistinguishable -- the reporter saw "No drawers found matching
  source-file=...", exit 0, then ``mempalace mined`` still listing 115
  drawers for that path. Every purge outcome now names the target it
  operated on; a zero match exits 1, and an unreachable palace or a
  failed delete exits 1 rather than 0. Under daemon-strict with no
  ``--palace``, ``purge --source-file`` routes to
  ``mempalace_delete_by_source`` and ``sync`` to ``mempalace_sync``
  instead of silently retargeting a local directory; ``purge
  --wing/--room`` is refused there (the daemon exposes no bulk wing/room
  delete) rather than quietly purging the wrong palace.

  Two defects in that daemon routing were caught in review and fixed
  before landing. ``--wing W --source-file F`` reached
  ``mempalace_delete_by_source``, which filters on ``source_file``
  **alone** — the source was deleted across every wing while the receipt
  printed ``wing=W source-file=F``, a narrowing flag silently dropped on
  a destructive command (27 of 5,477 sampled production sources live in
  more than one wing). That combination is now refused with exit 2. And
  ``sync --apply``, a guaranteed no-op on a service-backed palace until
  this change, became a live bulk delete with no prompt — measured at
  2,619 drawers over one wing's top 400 sources — so it now previews,
  reports, and confirms through the same gate ``purge`` uses, with a new
  ``--yes``/``-y`` skipping prompt and preview together. Adding that
  preview initially laundered away ``sync_palace``'s apply-scope rule
  (the preview is a dry run, which the rule permits), so the rule is
  extracted as ``sync.validate_apply_scope()`` and evaluated before the
  preview on both routes rather than restated in the CLI.

  *Tests:* 44 (test_cli_purge_sync_backend.py: TestBackendStoresDataLocally, TestPurgeOnServerBackend, TestPurgeZeroMatchIsLoud, TestPurgeFailuresAreNotSuccesses, TestPurgeUnderDaemonStrict, TestSyncOnServerBackend, TestSyncApplyAsksFirst, TestSyncUnderDaemonStrict)
  *Files:* `mempalace/cli.py`, `mempalace/palace.py`, `mempalace/sync.py`


- **Post-compaction recovery: clear the auto-query dedupe and re-inject wake-up content, not a pointer** ([`ddc6306`](https://github.com/techempower-org/mempalace/commit/ddc6306))
  A context compaction keeps the session id and throws the context away,
  which broke both halves of the palace's post-compaction behaviour. The
  per-session auto-query dedupe (#429) records the drawers already shown so
  they are not repeated; after a compaction those drawers are gone from the
  agent and still marked shown, so the dedupe suppressed exactly the
  material that had just been lost — and suppressed more of it the longer
  the session ran (measured on the desktop 2026-09-10: one live session's
  ``~/.mempalace/auto_query/injected/<session>.json`` held 119 ids). The
  hooks then offered a pointer, "run ``mempalace wake-up``", and fleet
  evidence from 2026-09-03 is that agents do not act on invitations; hooks
  that inject without asking do. ``mempalace.compact_recovery`` now runs on
  ``SessionStart(source=compact)``: it clears the session's dedupe file
  first and unconditionally — the half that needs no network — then fetches
  the wing's wake-up story and returns it as ``additionalContext``, content
  first and the pointer last. It reads Claude Code's SessionStart JSON on
  stdin, prints the hook payload on stdout and always exits 0, so a
  recovery aid can never fail a session; with the daemon down the dedupe is
  still cleared and the visible line says so, and a clear that could not
  remove the file reports 0 rather than the count it wanted. Measured end
  to end against the palace host: 125 ms total, 46 ms of it the daemon, ~900
  tokens injected. The dedupe file moved to ``auto_query.injected`` so the
  SessionStart path can clear it without importing the classifier, and
  ``runner`` gained two public seams so the recovery reuses one daemon
  transport and one hook-safe key lookup. Capped by
  ``compact_recovery.max_chars`` (``COMPACT_RECOVERY_MAX_CHARS``, default
  4000 chars ~= 1000 tokens). The daemon timeout is sized for the
  *sleeping* host rather than the happy path: the palace host is Slumber-Ward
  sleepable and a sleeping host blackholes the SYN instead of refusing it,
  so ``connect()`` blocks for the whole ceiling — measured 4,074 ms, 81% of
  the hook's own 5 s timeout and 8x the 500 ms startup-injection budget,
  for a call that answers from cache in 33-48 ms. 1.5 s keeps a sleeping
  host under 2 s of hook time with ~30x headroom over the observed round
  trip. ``hooks/palace-session-start.sh`` is now in the repo as the
  canonical copy; its compact branch is one delegated call.

  *Tests:* 22 (test_compact_recovery x18, test_session_start_hook_compact x4)
  *Files:* `mempalace/compact_recovery.py`, `mempalace/auto_query/injected.py`, `mempalace/auto_query/runner.py`, `mempalace/config.py`, `hooks/palace-session-start.sh`


- **Daemon-strict mine refuses to derive a wing from a document path it cannot classify locally** ([`180d8eb`](https://github.com/techempower-org/mempalace/commit/180d8eb))
  The daemon-strict branch decided file-vs-directory with ``is_file()`` on
  the CLIENT filesystem while the daemon mines its own host's copy. A path
  present there and absent here answered False, fell through to the
  directory rule, and derived the wing from the FILENAME — measured,
  ``~/Projects/2g/CLAUDE.md`` lands in a wing called ``claude.md``. Silent,
  permanent misfiling of exactly the kind targeted re-index exists to
  prevent. The disagreement is one-sided: for a directory "basename" is
  right whether or not we can see it, while a file's wing comes from its
  project root, so only a file misfiles. An unresolvable path carrying a
  suffix the miner reads as text now exits 2 naming ``--wing``, quoting the
  junk wing it declined to use; anything else keeps the historic rule.
  Deliberately not a blanket refusal — the daemon legitimately mines paths
  the client cannot see (synced, or ``PALACE_DAEMON_PATH_MAP``-remapped),
  a contract ``test_routes_projects_mode_to_daemon`` has pinned since before
  single-file mining existed. Residual hole, stated in the docstring rather
  than papered over: a remote-only file with no suffix still takes the
  basename rule.

  *Tests:* 3 (test_cli_mine_single_file: refusal, explicit --wing, unseen directory)
  *Files:* `mempalace/cli.py`


- **Postgres write path scrubs lone surrogates, nested metadata and ids, not just top-level NULs** ([`4963eda`](https://github.com/techempower-org/mempalace/commit/4963eda))
  ``backends/pgvector.py`` has stripped both byte classes Postgres refuses
  since upstream #1829/#1833 — NUL and lone UTF-16 surrogates — because one
  stray byte anywhere in a mined corpus aborts the whole batch.
  ``backends/postgres.py`` only ever grew the NUL half (#417), and only over
  documents and top-level metadata values, leaving three live ways for a
  single transcript to take down a mine: a lone surrogate (psycopg cannot
  UTF-8-encode the parameter, and ``json.dumps`` escapes it to a ``\udXXX``
  sequence the ``::jsonb`` cast rejects); a NUL nested one level down in a
  list, a sub-dict or a dict key, which serialized to an escape the same
  cast rejects; and ids, which bind into a ``text`` column unscrubbed.

  ``_replace_nul_bytes`` is widened into ``_scrub_unstorable``, keeping
  #417's contract exactly — U+FFFD substitution plus a counted
  ``nul_bytes_replaced``, so the substitution stays provenanced and never
  silent — and adding the symmetric ``lone_surrogates_replaced``. It now
  runs at all four bind sites rather than only ``add``/``upsert``:
  ``update()`` serializes metadata into its own ``::jsonb`` cast, and
  ``get()``/``delete()`` bind ids into text comparisons, so scrubbing writes
  alone would have filed a drawer under an id its own caller could no longer
  look up.

  ``pgvector.py`` is byte-identical to ``upstream/develop`` and is left that
  way — sharing a helper would make every future upstream sync conflict on
  it. The drift the issue was filed about is caught instead by a parity test
  driven by pgvector's own sanitizers: after our scrub, ``_strip_nul`` and
  ``strip_lone_surrogates`` must both find nothing left to do. The
  substitution policies differ on purpose (pgvector deletes the byte, this
  fork replaces and counts it), so the compared invariant is storability,
  not equality.

  *Tests:* 21 (test_postgres_unstorable_bytes: surrogate replace + count, astral pairs intact, id scrub, nested metadata + keys, scalars unchanged, #417 contract, four bind sites, 8-case pgvector parity sweep)
  *Files:* `mempalace/backends/postgres.py`, `tests/test_postgres_unstorable_bytes.py`, `tests/test_postgres_nul_bytes.py`


## [2026-09-03]


### Added


- **mempalace doctor — one-screen health check of the memory workflow (bridge, daemon, wing, hooks, replay)** ([`04dde83`](https://github.com/techempower-org/mempalace/commit/04dde83))
  Five check lines: MCP bridge resolvable on PATH, daemon reachable + palace
  size, this project's wing present (drawers + rank), save hooks firing
  (hook.log freshness), replay backlog. Exits non-zero if a layer is broken;
  ``--json`` for scripts. Guards the failure mode where the MCP bridge was
  unresolvable fleet-wide for days and nothing surfaced it (#425). Validated
  all-green by a fresh session on turn 1.

  *Tests:* 4 (test_cli_doctor)


### Changed


- **Legacy hallways verb deprecated in favour of hallway list; now honours --json (#407)** ([`1509c32`](https://github.com/techempower-org/mempalace/commit/1509c32))
  Prints a one-line stderr notice pointing at the first-class daemon-routed
  verb and emits JSON when asked instead of silently ignoring ``--json`` (a
  ``jq`` pipeline used to receive human text and exit 0). Kept for scripts;
  removal is a later release.

  *Tests:* 1 (test_cli_hallways)


### Fixed


- **Wing-scoped vector search no longer returns 0 rows: enable pgvector hnsw.iterative_scan per connection** ([`2ea774d`](https://github.com/techempower-org/mempalace/commit/2ea774d))
  A filtered kNN (``WHERE wing = %s ORDER BY embedding <=> q LIMIT k``) is
  planned as an HNSW index scan *then* a filter: the index hands back its
  ``ef_search`` nearest rows palace-wide and the filter discards the ones
  outside the wing, so a wing outside the global top-N got zero rows however
  good its best match was (``EXPLAIN: Rows Removed by Filter: 47`` on the
  757K-drawer production palace; same query unscoped returned 20, exact scan
  returned 5). Two fleet sessions reported this as a "bm25-fast misroute with
  no fallback" — every arm was genuinely empty. ``SET hnsw.iterative_scan =
  relaxed_order`` is now issued on every new backend connection (pgvector
  >= 0.8; session-scoped, connection is autocommit; tolerated on older
  pgvector; ``MEMPALACE_PG_HNSW_ITERATIVE_SCAN`` knob). The CLI's
  both-arms-empty case now sets a ``fallback`` field and carries hybrid's
  warnings instead of a bare "0 results" under a bm25-fast banner.
  Acceptance: the exact fleet repro went from 0 results to the curated fact
  file at 0.575, top hit.

  *Tests:* 6 (test_postgres_iterative_scan x5, test_cli_daemon both-empty)
  *Files:* `mempalace/backends/postgres.py`, `mempalace/cli.py`


- **Curated memory-file hits clear a lower confidence floor; harness prompt-echo drawers filtered as exhaust** ([`31b74d9`](https://github.com/techempower-org/mempalace/commit/31b74d9))
  The flat 0.50 floor (#422) suppressed a correct 0.486 curated-memory-file
  hit — "flat thresholds punish exactly the corpus you just added" (fleet
  finding, openwrt-a0). One-fact-per-file ``memory/*.md`` drawers now clear
  ``floor - 0.10``. Harness prompt-echo drawers ("Investigate per the
  method…", "Get started. Read…") are instruction text mirrored back, not
  knowledge — filtered like session manifests in auto-query and wake-up L1
  (gnome-speaks-46).

  *Tests:* 3 (test_auto_query_quality)


- **Only the MCP-server entrypoints parse argv at import; other importers get defaults (#409)** ([`e3e0579`](https://github.com/techempower-org/mempalace/commit/e3e0579))
  Importing ``mempalace.mcp_server`` parsed the *importing* process's argv
  at module scope: a live ``mempalace --palace X wings --json`` left
  ``MEMPALACE_PALACE_PATH`` set process-wide, and ``--backend
  not-a-real-backend`` anywhere in argv made the import raise ``KeyError``.
  ``_is_server_entrypoint()`` gates the parse (mempalace-mcp / mcp_server.py
  argv0, or ``__main__`` = mempalace.mcp_server/mcp_proxy;
  ``MEMPALACE_MCP_PARSE_ARGV=1`` forces it). Fallout: the palace-daemon had
  relied on this scrape by accident and fell back to ``~/.mempalace/palace``
  — fixed in palace-daemon#250 (resolve ``--palace`` before the import) plus
  an explicit env var on the host.

  *Tests:* 5 (test_mcp_server_argv_guard, incl. subprocess imports both ways)


- **AGE knowledge-graph connection survives a bad query (rollback) and a dead socket (reconnect once) (#405)** ([`2135df7`](https://github.com/techempower-org/mempalace/commit/2135df7))
  ``KnowledgeGraphAGE`` is cached process-wide (``mcp_server._call_kg``, the
  daemon), so one ``QueryCanceled`` (statement_timeout) left the transaction
  aborted with no rollback and every later statement failed; a dead socket
  (host suspend/resume) left the connection closed. Measured: one slow walk
  took KG reads down for every client on the host, three times in a day.
  ``_with_conn_retry`` wraps ``_run_cypher``/``_cypher_scalar``:
  statement-level errors roll back and re-raise unchanged; connection-level
  errors drop the socket, reconnect once, retry.

  *Tests:* 5 (test_kg_age_reconnect, scripted fake psycopg2)


- **Replay drops legacy whole-project convos requests instead of re-mining them forever (#426)** ([`b5b774f`](https://github.com/techempower-org/mempalace/commit/b5b774f))
  ``~/.mempalace/pending/*.jsonl`` held dir-shaped ``mode: convos`` entries
  from before single-transcript ingest; every replay re-posted a whole
  project directory mine (hours on the write lock) and the entry survived to
  be replayed again. ``_is_legacy_dir_request()`` (convos mode, non-.jsonl
  path under ``/.claude/projects/``) consumes them and reports
  ``dropped_legacy``; the daemon now refuses them at ``/mine`` too.

  *Tests:* 3 (test_pending_queue)


- **wake-up L1 skips bookkeeping drawers (AUTO-SAVE, manifests) and ranks curated memory files first (#421 #423)** ([`a4012dd`](https://github.com/techempower-org/mempalace/commit/a4012dd))
  L1 was ~80% ``AUTO-SAVE`` lines and session manifests on busy wings.
  ``_is_exhaust_drawer`` skips them; ``_is_curated_source`` boosts
  ``memory/*.md`` drawers to importance 4.0 so a fresh session opens on the
  distilled facts. Fleet validation (labels-de): "not one AUTO-SAVE line" —
  the whole scry chain, token scheme, and three registration failures with
  their causes, in ~778 tokens.

  *Tests:* 6 (test_layers)


- **tool_checkpoint forwards session_id to the diary write; declared in both tool schemas (#408)** ([`e5e31f0`](https://github.com/techempower-org/mempalace/commit/e5e31f0))
  ``mempalace_checkpoint`` dropped the caller's ``session_id`` on the way to
  ``tool_diary_write``, so checkpoint diaries could not be tied back to the
  session that wrote them. Threaded through and declared in
  ``mempalace_checkpoint.diary`` and ``mempalace_diary_write``.

  *Tests:* 2 (test_checkpoint_session_id)


- **Hooks ask the daemon to run checkpoint mines in the background (202 + serial drain) — no more 30s timeouts, journaled replays, and double mines** ([`79b192b`](https://github.com/techempower-org/mempalace/commit/79b192b))
  ``_post_daemon_mine`` sends ``background: true``. The daemon (palace-daemon
  #242–#244) queues the mine, answers 202 in ~2ms, drains serially, requeues
  on palace-lock contention instead of quarantining, and recovers an
  interrupted batch at startup. Before: ``/mine`` blocked until the subprocess
  finished, the hook's 30s timeout fired on every real mine, a replay was
  journaled, and the daemon finished the original anyway — every long mine
  ran twice and the write lock stayed hot (#426; design palace-daemon#233).

  *Tests:* 1 updated (test_hooks_cli payload contract)


- **Thin-vector warning no longer tells pgvector users to rebuild an HNSW index** ([`43d3a28`](https://github.com/techempower-org/mempalace/commit/43d3a28))
  The ``vector ranked N — run mempalace repair to rebuild the HNSW index``
  warning is a ChromaDB diagnosis. On postgres the same shape means the query
  has no semantic neighbour inside the distance threshold (an identifier-soup
  query on a healthy 86K-drawer wing scored 0.359 and an agent nearly ran a
  long, pointless rebuild under the write lock). Backend-aware wording now
  explains the threshold and suggests identifiers / broader phrasing /
  ``--max-distance``, stating explicitly that it is not an index fault.

  *Tests:* 2 (test_vector_underdelivered_warning)


- **Checkpoint ingest mines THIS transcript, not the whole project dir (#414/#426 mechanism)** ([`16a5236`](https://github.com/techempower-org/mempalace/commit/16a5236))
  In daemon-strict mode ``_ingest_transcript`` posted ``path.parent`` — the
  whole project transcript directory — so every Stop/PreCompact checkpoint
  re-mined every session in the project. Measured: one such mine ran 6h06m
  (2h CPU) holding the palace write lock while three sessions were live.
  Post the single ``.jsonl`` (convo_miner already supported it; the daemon
  side accepts it via palace-daemon#241 ``_is_mineable_path``).

  *Tests:* 1 updated (test_ingest_transcript_routes_through_daemon)


- **Auto-query signal quality: user's-words depth query + wing inventory, peer-block stripping, identifier signals via BM25 fast route, exhaust filter, 0.50 floor, per-session dedupe, curated-first, visible receipts (#419 #420 #422 #424)** ([`0d92cef`](https://github.com/techempower-org/mempalace/commit/0d92cef))
  Fleet check-in of all 8 live sessions (2026-09-03): 7 had never deliberately
  queried the palace, because the auto-query returned the same session-manifest
  / diary AUTO-SAVE drawers every turn, fired on generic English scraped from
  peer-agent messages, and never on domain identifiers. Fixes: the depth
  refresh searches with the user's own words (wing-scoped, over-fetched) and
  carries a wing inventory line; ``<cross-session-message>`` /
  ``<teammate-message>`` / ``<system-reminder>`` blocks are stripped and
  sentence-initial generic capitals no longer score; identifier-shaped tokens
  are first-class signals retrieved per-term through the daemon's BM25 fast
  route (20–300ms vs 3–5s hybrid on an 86K-drawer wing) with hybrid fallback;
  sessions/diary/checkpoint exhaust and below-floor hits (similarity < 0.50,
  BM25-only < 1.5) never inject; a drawer is never injected twice per
  session; curated ``…/memory/*.md`` drawers rank first; every fired query
  emits a ``RECEIPT`` the hook renders as a visible terminal line
  (``✦ palace ← "…" [wing] → 3 hits via bm25-fast (34ms)``), including
  timeouts and cached fires. Umbrella: #428.

  *Tests:* 17 (test_auto_query_quality) + 5 updated


### Performance


- **Re-mine a transcript incrementally — embed only new or changed chunks; stored drawers are the watermark (#414)** ([`cf1e997`](https://github.com/techempower-org/mempalace/commit/cf1e997))
  Per pass: prefetch id→document for the source file, plan deterministic
  ids, delete only orphans, metadata-only ``update()`` of
  ``source_mtime``/``chunk_total`` on byte-identical chunks (before the new
  upserts, so a mid-pass crash leaves count < chunk_total and the
  completeness rule re-mines), then embed + upsert only new/changed chunks.
  No new watermark storage; cross-host safe. Measured on a 16 MB live
  transcript: first mine 1446 texts / 52.5 s; re-mine after 10% append 77 /
  3.9 s; touch-only 0 / 1.3 s. Fallbacks: prefetch failure → full rebuild;
  update failure → re-file in full.

  *Tests:* 15 (13 unit + 2 end-to-end counting texts that reach the embedder)


## [2026-09-01]


### Changed


- **Sync upstream/develop through v3.9.0 (e8098348): 101 commits — durable config writes, strategy-aware candidate pools, BM25-under-threshold admission, search hub-forward, embeddinggemma batch override, cli_compatible search** ([`09713d9`](https://github.com/techempower-org/mempalace/commit/09713d9))
  Fourth large sync (merge commit, per the post-#394 rule). Upstream
  brought: atomic + fsync'd config persistence with symlink-following
  and unreadable-file quarantine (``_persist_file_config``), a
  strategy-aware candidate pool (``_candidate_pool_limits`` — union
  keeps the requested top-vector slice, the vector path stays 4×
  wide through closet enrichment), BM25 lexical hits admitted under
  a strict ``max_distance`` by computing their stored-embedding
  distance (af7bca77 — replaces the old skip-entirely rule), CLI
  search forwarding to a live hub, ``cli_compatible`` search for the
  hub forwarder, an ``update`` CLI verb, and the embeddinggemma
  ``session.run()`` sub-batch override (#2330).

  Fork-preserved through 15 conflict files: hybrid-default search
  (``candidate_strategy="hybrid"`` — validation extended rather than
  upstream's vector/union set, with unset-vs-explicit preserved so
  ``cli_compatible`` still rejects only explicit non-vector picks),
  adaptmem_ft beside the new embeddinggemma batch kwarg, the
  daemon-strict CLI search block ahead of upstream's hub-forward,
  the drawer/read/graph CLI verb families in the dispatch dict, the
  date-window full-pool rule composed with the new pre-enrichment
  trim, and the postgres BM25 arm conservatively keeping the old
  distance-guarantee (it has no stored-embedding access, so
  upstream's admit-under-threshold path can't apply). The
  ``sqlite_bm25_fallback`` top-up entries gained ``source_path`` /
  ``authored_at`` — the one builder missing the shared entry shape,
  exposed by the wider enrichment pool. Tool surface is 49 (upstream
  absorbed most previously-upstreamed fork tools; their four still
  fork-only tool docs re-added to ``mcp-tools.md``). Upstream's
  version-gated repair test feature-detects ``pathname2url``
  behavior instead (3.13 semantics were backported to 3.12.13).


## [2026-08-21]


### Added


- **CLI wave 3/3: `mempalace diary`, `kg`, `walk` and `rate` first-class verbs (#354, #357, #359, #361)** ([`ff9ee22`](https://github.com/techempower-org/mempalace/commit/ff9ee22))
  Third lane of the CLI wave: ``diary write|read --agent``, ``kg
  add|invalidate|timeline`` (no ``kg stats`` — redundant with
  ``status``, parser-rejection test pins the decision), ``walk``
  with ``--follow palace|tunnels``, and ``rate``. Destructive verbs
  gate on ``--confirm`` and refuse hard when non-interactive.
  ``kg timeline`` documents the backend's 100-row cap
  (``_KG_TIMELINE_TOOL_CAP``) instead of silently truncating.

  All three lanes route daemon-first through the shared helpers that
  landed with the wave: ``_import_mcp_server()`` (stdout-hijack
  repair around the mcp_server import, with a subprocess test
  pinning the statement-order property it relies on) and the
  env-scoped ``--palace`` context manager (``MEMPALACE_PALACE_PATH``
  snapshot taken above the import, so mcp_server's module-scope argv
  parse can't leak it — #409 tracks moving that parse into main()).

  *Tests:* 83 (test_cli_diary, test_cli_kg, test_cli_walk, test_cli_rate)


- **CLI wave 2/3: `mempalace wings`, `taxonomy`, `aaak spec`, `hallway`, `checkpoint --dry-run` (#356, #358, #360, #362)** ([`2848e96`](https://github.com/techempower-org/mempalace/commit/2848e96))
  Second lane: ``wings --sort name|count`` (REST-first via the
  daemon's fast status endpoint — 0.33s live where the MCP tool
  times out at 620K drawers, palace-daemon#239 tracks
  fast-intercepts for the rest), ``taxonomy [--wing]``, ``aaak
  spec`` (raw dialect spec on stdout), ``hallway list|delete``
  (coexists with legacy ``hallways``; deprecation is #407), and
  ``checkpoint --dry-run``. #360's ``--session``/``list`` flags were
  deliberately not built — the underlying tool has no session
  concept; palace-daemon#240 + #408 track growing one properly.

  *Tests:* 82 (test_cli_wings, test_cli_taxonomy, test_cli_aaak, test_cli_hallway, test_cli_checkpoint)


- **CLI wave 1/3: `mempalace drawer get|add|delete|update` and `duplicate check` (#355, #363)** ([`836d1a1`](https://github.com/techempower-org/mempalace/commit/836d1a1))
  First lane of the ten-issue CLI wave (#191 umbrella): first-class
  ``drawer`` verbs and ``duplicate check``. ``drawer update``
  rewrites metadata only — a guard test pins that content is
  immutable (verbatim-always). ``drawer delete`` gates on
  ``--confirm``. Introduced the canonical ``_import_mcp_server()``
  helper every later lane adopted: repairs the #225 stdout hijack
  around local-path imports, prefers the caller's live stream over
  mcp_server's import-time snapshot, and documents the one residual
  case (stdout already aliased to stderr on entry) as out of scope.

  *Tests:* 66 (test_cli_drawer, test_cli_duplicate)


## [2026-08-20]


### Changed


- **Sync upstream/develop through v3.8.0 (3e56979f): 166 commits — date-window search (since/before), openai-compat embeddings, RFC 002 adapter dispatch (#2062), mcp_proxy entry point, chunk_total metadata; ancestry repaired so future syncs replay only new commits** ([`b3527b1`](https://github.com/techempower-org/mempalace/commit/b3527b1))
  Third large sync. Ancestry first: #394 landed as a squash merge, so
  git's merge base stayed pre-v3.7 and this sync initially wanted to
  replay all 433 already-resolved commits. A tree-identical
  ``merge -s ours 8516db7f`` records the true synced point; from here
  on sync PRs land as MERGE COMMITS, never squash.

  Upstream brought: ``since``/``before`` date-window filtering across
  search/list/CLI (#463 family), the ``openai-compat`` embedding
  backend (local /v1/embeddings servers), formalized RFC 002
  source-adapter dispatch with typed exits (#2062 — the fork's
  adapter lineage coming home; ``cmd_mine --source`` now uses it),
  ``mempalace-mcp`` console script repointed at ``mcp_proxy``,
  ``chunk_total`` drawer metadata + interrupted-mine cleanup
  (#2183/#2122), read-paired ``source_mtime`` (#22), overview-cache
  invalidation on writes, and Termux/Docker install docs.

  Fork-preserved through 15 conflict files: adaptmem_ft encoder
  (alongside openai-compat — four embedding options now), novelty
  tagging threaded into the restructured miners next to
  ``chunk_total``, daemon-strict CLI routing (now getattr-tolerant of
  minimal configs), the delegating CLI ``search()`` with upstream's
  window parse + HNSW fence composed in, room-taxonomy warnings next
  to upstream's cache invalidation, tags + the ``96f83d7`` union
  guard. Window correctness extended to every fork-only candidate
  source upstream couldn't know about: the postgres BM25 arm, the
  graph expansion in ``_merge_hybrid_candidates``, and the sqlite
  fallback top-up all honor ``[since, before)``; the pre-fusion trim
  keeps the full in-window pool so BM25-strong drawers deep in the
  vector order still surface (upstream review finding, fork flow).


## [2026-08-09]


### Changed


- **Sync upstream/develop through v3.7.0 (8516db7f): 433 commits — hub forward, temp-collection repair promote, round-trippable drawer IDs, kg_supersede, HNSW CLI fence, 62 conflict files resolved** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  Second large sync (the first was ``b46f18d``, post-v3.5.0). Brings
  v3.6.0 + v3.7.0: the ``mempalace serve`` hub + hook forwarding,
  temp-collection repair promotion with backup-restore semantics,
  round-trippable drawer IDs (#2090), ``kg_supersede`` (#2014-family),
  the CLI HNSW-divergence fence, ``normalize_conversations``
  per-conversation dedup, daemon lock-contention retry (#2029), and
  repair ``--dry-run`` honored for ``--mode from-sqlite`` (#2138).

  Fork-preserved through 62 conflict files: the postgres/pgvector/AGE
  backend dispatch (incl. the ``96f83d7`` union-merge guard, now with
  upstream's ``drawer_id`` field composed in — ``TestUnionPostgresPath``
  green), ``_coerce_wing``, daemon-strict hook routing (now nested
  inside upstream's one-probe ``_hook_write_routing_context``),
  ``hook_verbatim_mode`` threaded through upstream's restructured
  ``normalize``/``convo_miner``, the #1367 embeddings-preserve ported
  onto the new repair flow, adaptmem_ft dispatch, and the daemon-routed
  CLI surface. Precompact adopts upstream's active-transcript-only
  mining. MCP tool surface is now 48 tools (upstream additions on the
  fork's 39); doc/manifest counts reconciled against ``mcp_server.TOOLS``.


### Fixed


- **Postgres backend: _coerce_wing write guard — wing-less writes land in 'general' (not the '' column default) and separator/case variants normalize; scripts/wing_hygiene.py migrates the historical rows (dry-run default)** ([`979da51`](https://github.com/techempower-org/mempalace/commit/979da51))
  The drawers table's wing column defaults to ``''::text``, so any
  writer that omitted the key filed drawers under an unreachable
  empty-string wing (54 smoke-test drawers leaked on 2026-05-12),
  and raw-dirname writers forked near-duplicate wings
  (``kiyo-xhci-fix`` vs ``kiyo_xhci_fix``). ``_coerce_wing`` now
  guards every postgres write choke point — upsert, update, and
  ``rename_wing``'s destination (the source stays literal so
  operators can rename *away* from a malformed wing). The one-off
  migration for historical rows is ``scripts/wing_hygiene.py``
  (dry-run by default; ``--commit`` / ``--delete-debris`` are
  operator calls, tracked in #381). Issue #381.

  *Tests:* 18 pure tests (test_wing_coercion.py) + 2 TEST_POSTGRES_DSN-gated integration tests
  *Files:* `mempalace/backends/postgres.py`, `scripts/wing_hygiene.py`, `tests/test_wing_coercion.py`, `tests/test_backends_postgres.py`


- **sync-outline: empty-secret env vars fall back to documented defaults; unreachable nightly cron retired (0-for-41 by construction) — workflow_dispatch stays** ([`5227da4`](https://github.com/techempower-org/mempalace/commit/5227da4))
  Part of #368. With the ``OUTLINE_BASE_URL`` secret absent, CI
  substitutes an empty string that the ``.get`` default passed
  through, breaking every URL join; ``or``-fallbacks fix that.
  The nightly schedule could never succeed from hosted runners —
  the self-hosted Outline's name resolves to a Tailscale CGNAT address — so
  the cron trigger is retired in favor of manual dispatch until
  the homelab-timer half of #368 lands.

  *Files:* `scripts/sync-outline.py`, `.github/workflows/sync-outline.yml`


- **Searcher: restore mempalace_search on postgres — guard capability-path conversion in union merge (UnboundLocalError since the 2026-07-02 sync)** ([`96f83d7`](https://github.com/techempower-org/mempalace/commit/96f83d7))
  The ``b46f18d`` upstream sync kept upstream's unconditional tail of
  ``_merge_bm25_union_candidates`` (``bm25_extra = []`` + ``for hit in
  lexical.hits``) after the fork's postgres dispatch branch. On the
  postgres backend the fetched BM25 candidates were clobbered and the
  loop read ``lexical`` — bound only on the capability path — raising
  ``UnboundLocalError`` on every union/hybrid search. MCP
  ``mempalace_search`` and REST ``/search`` 500'd from 2026-07-02
  until the 2026-08-09 deploy (issues #378/#384); ``/health`` stayed
  green throughout, which spawned palace-daemon#229 (``/health/ready``).
  The fix binds both names before the try and converts lexical hits
  only when the capability path fetched them; ``TestUnionPostgresPath``
  now guards the arm for the next sync (#383 watch item).

  *Tests:* TestUnionPostgresPath — first coverage of the fork-only postgres arm
  *Files:* `mempalace/searcher.py`, `tests/test_hybrid_candidate_union.py`


## [2026-07-02]


### Changed


- **Sync upstream/develop through da5a48c (post-v3.5.0): remote MCP server w/ TLS + read-only, graph auto-population, Qdrant facets, list_drawers date filters, 213 commits** ([`b46f18d`](https://github.com/techempower-org/mempalace/commit/b46f18d))
  Merged 213 upstream commits (post-v3.5.0 ``da5a48c``). Notable
  upstream additions: the turnkey secure remote MCP server with TLS and
  a read-only server mode (#1877 / #1900), associative-graph
  auto-population from mined sessions + ``cmd_hallways`` (#1895),
  Qdrant server-side metadata facets (#1868), ``since``/``before``
  date filters on ``list_drawers`` (#1128 / #1891), authored-timestamp
  preservation from transcripts (#1890), ``mine_palace_lock``
  re-entrancy for the HTTP transport (#1859), a pgvector metadata-only
  fetch fix (#1892), SQLite magic-header ``detect()`` (#1893 / #1896),
  FTS5 auto-heal (#1878), a host-root-logger fix (#1860 / #1885),
  LaTeX extensions, and dependency bumps (ruff 0.15.20).

  ~50 conflicted files resolved by composing rather than choosing
  sides: ``tool_list_drawers`` carries BOTH the upstream date filters
  and the fork tag filters; ``tool_status`` keeps the fork's postgres
  fast path (#267) and gains the upstream facets sweep; the HTTP
  transport keeps host pinning and gains TLS + read-only; the merged
  plugin hook config stays the fork's five-event ms-timeout shape. The
  merged MCP tool surface stays at 39 tools (upstream's 34 plus fork
  tools); all doc and manifest tool-count claims reconciled against the
  live ``mcp_server.TOOLS`` count.

  *Files:* `mempalace/mcp_server.py`, `mempalace/searcher.py`, `mempalace/cli.py`, `mempalace/convo_miner.py`, `mempalace/embedding.py`, `mempalace/backends/base.py`, `mempalace/backends/pgvector.py`, `tests/conftest.py`, `tests/test_mcp_server.py`, `tests/test_backends.py`


### Performance


- **Auto-query: TTL cache for the deterministic depth-refresh injection — repeat fires 0ms vs ~850ms daemon round-trip** ([`be903e6`](https://github.com/techempower-org/mempalace/commit/be903e6))
  The periodic depth refresh fires a deterministic query ("session
  context <wing>") whose warm daemon round-trip measures ~780–880ms —
  well over the 500ms hook latency budget — while its results barely
  change within a session. Repeat fires are now served from a small
  on-disk TTL cache (default 900s; ``auto_query.depth_cache_ttl`` /
  ``AUTO_QUERY_DEPTH_CACHE_TTL``, 0 disables): live A/B shows the
  second fire at 202ms end-to-end with 0ms daemon time vs 957ms cold.
  Only the first fire per TTL window pays the daemon call; every path
  fails open, and content-driven queries are never cached.

  *Tests:* 8 tests (TestCacheKey, TestRoundTrip, TestRunnerIntegration)
  *Files:* `mempalace/auto_query/depth_cache.py`, `mempalace/auto_query/runner.py`, `mempalace/config.py`, `tests/test_auto_query_depth_cache.py`


## [2026-07-01]


### Fixed


- **Auto-query firing fixes: frozen turn counter, dead wing scoring, lowercase entities, turn-1 cadence** ([`fad3e27`](https://github.com/techempower-org/mempalace/commit/fad3e27))
  Auto-query was injecting on only ~1.7% of real prompts because of
  three defects, not a threshold preference (found by a read-only
  investigation against the 3,935-decision corpus). The hook derived
  its session id from the never-set ``CLAUDE_SESSION_ID`` env var, so
  the time-based fallback minted a fresh id every prompt and froze the
  turn counter at 1 — the periodic depth signal could never fire. Wing
  scoring was dead in production: ``mempalace_list_wings`` over
  ``/mcp`` scans every drawer and times out, so ``known_wings`` was
  always empty and the +3/+2 bonuses never fired. And the capital-only
  entity regex made lowercase project names invisible.

  Fixes: session id now comes from the hook's stdin JSON (fallback
  ``CLAUDE_CODE_SESSION_ID``); wings are fetched from the fast
  ``/status/fast`` route and cached to disk so scoring survives a
  sleeping daemon; a lowercase wing/alias pass (word-boundary,
  min-length 5, common-word blocklist) registers terse lowercase
  mentions; path/orchestration stopwords stop junk fires on
  ``~/Projects`` fragments; the depth refresh fires on turn 1 and
  every 10 turns (most sessions are short — turn-15 left the majority
  with zero recall); an optional known-entities registry is loaded
  when present. The firing threshold is intentionally unchanged.

  *Tests:* 21 tests (TestDepthSignal, TestLowercaseWingMatch, TestPathAndOrchestrationNoise, TestWingCache, TestKnownEntitiesLoad, TestSessionIdFromStdin)
  *Files:* `mempalace/auto_query/signals.py`, `mempalace/auto_query/__main__.py`, `hooks/palace-auto-query.sh`, `tests/test_auto_query_signals.py`, `tests/test_auto_query_main.py`, `tests/test_auto_query_hook.py`


## [2026-06-29]


### Added


- **Auto-query: periodic depth signal, unknown-entity 0->1 bump, broader temporal patterns** ([`864d7a4`](https://github.com/techempower-org/mempalace/commit/864d7a4))
  Added a content-independent periodic depth signal to auto-query: a
  broad project-scoped palace pull that re-anchors context mid-session
  to counteract "lost in the middle" attention degradation. Routed at
  priority 1.5 (below task resumption, above content-derived signals).
  Also bumped unknown-entity score 0 -> 1 (a bare capitalized name is
  a weak-but-real recall signal) and broadened the temporal patterns
  (recently, a while ago, few days ago, last sprint, back when, used
  to). Landed with the PostCompact timeout-bounds fix for the plugin
  hook config.

  *Tests:* 26 tests (TestDepthSignal, TestDepthRoute, broadened temporal patterns)
  *Files:* `mempalace/auto_query/signals.py`, `mempalace/auto_query/router.py`, `mempalace/auto_query/__init__.py`, `mempalace/auto_query/runner.py`, `tests/test_auto_query_signals.py`, `tests/test_auto_query_router.py`


## [2026-06-26]


### Changed


- **Sync upstream/develop through v3.5.0 (73e74bf): MCP HTTP transport, source_file filter, checkpoint tool, SessionEnd hook, 185 commits** ([`8711e1c`](https://github.com/techempower-org/mempalace/commit/8711e1c))
  Merged 185 upstream commits (v3.4.1 ``b5c79a1`` + v3.5.0 ``e8f96dd``).
  Notable upstream additions: the MCP HTTP transport with a
  DNS-rebind guard (#1806), the ``mempalace_checkpoint`` batch-save
  tool, ``delete_by_source`` (#1722), the ``source_file`` search
  filter (#1815), a security-hardening bundle (#1864), the
  all-layer-0 HNSW quarantine fix (#1716), Cursor / Continue.dev /
  Gemini-CLI session adapters, the SessionEnd save hook (#1341), and
  an opt-in local write daemon (#1783 family).

  27 conflicts resolved by composing rather than choosing sides: the
  fork's tags filter, RRF fusion, ``adaptmem_ft`` encoder, verbatim
  mode, and PALACE_DAEMON_URL routing now coexist with the upstream
  additions. ``build_where_filter`` carries both the fork ``tags``
  (``$contains_all``) and the upstream ``source_file`` clauses;
  ``tool_search`` / the BM25 mergers thread both. The fork's
  postgres/RETIRED-marker preflights run alongside upstream's
  missing-db check; both daemon abstractions (fork HTTP + upstream
  job-queue) are kept, with an explicit ``mine --daemon`` flag taking
  precedence over ambient HTTP routing. Embedder ORT thread cap
  (#1068) threaded through the EF constructors.

  *Files:* `mempalace/searcher.py`, `mempalace/mcp_server.py`, `mempalace/hooks_cli.py`, `mempalace/config.py`, `mempalace/cli.py`, `mempalace/embedding.py`, `mempalace/normalize.py`, `tests/conftest.py`


## [2026-06-14]


### Performance


- **Restore concurrent file mining via parallel-prepare/serial-write (regression from a dropped sync hunk); opt-in --workers** ([`42a107b`](https://github.com/techempower-org/mempalace/commit/42a107b))
  The ``--workers`` flag had been stranded in ``cli.py`` — advertised
  but consumed nowhere after an upstream sync dropped the
  ``ThreadPoolExecutor`` wiring originally added in ``5cd14bd``, so
  mining ran serially regardless of the flag. Re-implemented on the
  current architecture (not a cherry-pick) with a **parallel-prepare /
  serial-write** split: worker threads run the embedding-free prep
  (read, ``detect_room``, ``chunk_text``, chunk-cap, mtime/date) via
  ``_prepare_file``; the main thread performs every
  ``collection.upsert`` serially via ``_write_prepared`` under
  ``mine_lock``. Because embedding happens inside the backend's
  ``upsert(documents=...)`` and all upserts stay on the main thread,
  the encoder is single-threaded regardless of worker count — so this
  composes with the ONNX intra-op cap (upstream #1071) without
  depending on it, and the single-writer property structurally avoids
  the parallel-insert HNSW corruption class (#330). Default
  ``workers=1`` everywhere (sequential, zero behavior change);
  parallelism is opt-in. 3 new tests (workers=1 vs N equivalence,
  write-serialization, prep-error isolation).

  *Files:* `mempalace/miner.py`, `mempalace/cli.py`, `tests/test_miner.py`


## [2026-06-11]


### Changed


- **Sync upstream/develop through v3.4.0 (2ec4bae): RFC-001 backend stack, diary checkpoints restored, 113 commits** ([`373fdf2`](https://github.com/techempower-org/mempalace/commit/373fdf2))
  Merged 113 upstream commits (~40 PRs) including the v3.4.0 release
  and the RFC-001 pluggable-backend stack (#1679, #1727 metric-aware
  similarity, #1731/#1734 embedder identity, #1732 advisory-locked
  maintenance hooks), wing-normalize (#1675/#1702 — opt-in
  ``migrate-wings``, vetted safe for the production palace),
  delimiter-safe drawer ids (#1666, new drawers only), the
  additive-mining ``file_already_mined`` fix, and miner robustness
  (#1137/#1100/#1102/#1622/#1602). Headline resolutions: **diary
  checkpoints restored** (JP, 2026-06-11) — the silent stop-hook path
  writes a themed, agent_name-filed diary entry AND ingests the
  verbatim transcript, marker advancing only on confirmed diary
  write; ``palace.get_collection`` unified (upstream resolution +
  mismatch protection + embedder-identity enforcement, fork postgres
  DSN options + KG write-through); searcher keeps the fork pipeline
  with upstream's metric-aware ``_distance_to_similarity`` threaded
  through ``_hybrid_rank``; backend precedence aligned to RFC 001
  (config.json beats ``MEMPALACE_BACKEND``); MCP server now 39 tools.
  Suite: 4230 passed (was 3908 collected, now 4282).

  *Files:* `mempalace/palace.py`, `mempalace/searcher.py`, `mempalace/mcp_server.py`, `mempalace/hooks_cli.py`, `mempalace/config.py`, `mempalace/cli.py`


## [2026-06-10]


### Added


- **auto_wake: opt-in wake-on-demand for a sleeping palace-daemon host (wake command + /health poll + single retry)** ([`8e0d896`](https://github.com/techempower-org/mempalace/commit/8e0d896))
  The palace daemon often runs on a Wake-on-LAN-armed host that
  suspends to save power, so "connection refused" routinely means
  *asleep*, not *down*. With ``"auto_wake"`` configured in
  ``~/.mempalace/config.json`` (a command string, or an object with
  ``command`` / ``timeout_seconds`` / ``poll_interval_seconds``),
  the CLI's six daemon call sites route through
  ``auto_wake.urlopen_with_wake()``: on a connection-level failure
  it runs the wake command, polls ``/health`` until the deadline,
  and retries the original request once. HTTP errors never trigger
  a wake (the daemon answered — 404-fallback paths stay intact),
  the attempt is once-per-process, ``PALACE_AUTO_WAKE=0``
  force-disables, and any malformed config resolves to *off* — a
  typo must never make the CLI run an unexpected shell command.
  Hooks deliberately stay out: they have a latency budget, and
  their failed mines are already journaled and replayed by
  ``pending_queue``.

  *Tests:* 31 — tests/test_auto_wake.py (config normalization fail-open-to-off, HTTP-vs-connection eligibility gate, attempt/poll/deadline, once-per-process guard, urlopen wrapper retry)
  *Files:* `mempalace/auto_wake.py`, `mempalace/config.py`, `mempalace/cli.py`, `tests/test_auto_wake.py`


## [2026-05-31]


### Performance


- **AGE graph-walk: auto edge-endpoint indexes in backfill + bind anonymous RELATION targets (mempalace#335)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  Follow-ups to the Cat 7b hybrid-latency root-cause (palace-daemon
  ``docs/perf/2026-05-30-hybrid-graph-walk-latency.md``): the per-entity
  graph-walk Cypher in ``searcher._graph_expand_*`` and the daemon's
  ``/search/age-fused`` lookup were the entire hybrid-vs-union latency
  delta, for two reasons now fixed here.

  **Auto edge-endpoint indexes.** AGE only btree-indexes a label table's
  own ``id``, never the ``start_id`` / ``end_id`` graphid columns the edge
  walks join on — so every per-entity lookup parallel-seq-scanned the whole
  edge table (MENTIONS 6.69M rows on the prod palace, ~5.8s cold for a hot
  entity). ``KnowledgeGraphAGE._ensure_edge_endpoint_indexes`` now creates
  ``idx_mentions_{start,end}_id`` + ``idx_relation_{start,end}_id``
  (``CREATE INDEX IF NOT EXISTS``, skips any label whose table doesn't exist
  yet), mirroring ``_ensure_drawer_unique_index``. ``backfill_age.backfill``
  calls it after the edge pass so fresh palaces get the indexes
  automatically. Names/columns are kept in sync with palace-daemon's
  ``scripts/age_graph_indexes.sql`` + ``POST /backfill-age/indexes``
  (the operator-online ``CONCURRENTLY`` path).

  **Bind the anonymous RELATION target.** ``MATCH (a:Entity)-[r:RELATION]->()``
  left the far endpoint anonymous, so AGE built a Parallel Append over every
  vertex label (~1.58M rows) and nested-loop-joined to validate the endpoint,
  spilling to ``/dev/shm``. RELATION is always (Entity)->(Entity); binding the
  open end to ``:Entity`` collapses the Append to a single Entity scan and is
  row-for-row identical (verified on a 300K-edge AGE graph: ``->()`` and
  ``->(:Entity)`` both returned 1816 rows; with the start_id index the RELATION
  scan became a bitmap index scan, 152ms→46ms). All four expand sites updated.

  A third follow-up (raise ``mempalace-db`` off Docker's 64MB ``--shm-size``)
  is deploy-side — the container is built from the sibling ``disks`` repo, not
  provisioned here — so it's documented as an operator action in
  ``docs/operators/2026-05-31-age-graph-walk-shm-size.md`` (required value:
  ``--shm-size=256m``).

  *Tests:* 6 — tests/test_knowledge_graph_age.py::{test_edge_endpoint_index_targets_are_the_four_we_expect, test_ensure_edge_endpoint_indexes_skips_absent_then_installs} + tests/test_searcher_stopwords.py::TestGraphExpandBoundEndpoint (seeds/entities anonymous-target guards); the index test is a @pgmark integration run against a live AGE container (skip-when-absent → install-when-present → idempotent)
  *Files:* `mempalace/knowledge_graph_age.py`, `mempalace/backfill_age.py`, `mempalace/searcher.py`, `docs/operators/2026-05-31-age-graph-walk-shm-size.md`


## [2026-05-29]


### Added


- **pluggable adaptmem_ft encoder backend selectable via MEMPALACE_EMBEDDING_MODEL (closes #308)** ([`5fba6d8`](https://github.com/techempower-org/mempalace/commit/5fba6d8))
  The fork's encoder layer (``mempalace/embedding.py``) previously
  selected between ``minilm`` and ``embeddinggemma`` via
  ``MEMPALACE_EMBEDDING_MODEL``. AdaptMem-trained encoders (FT on
  LongMemEval, SentenceTransformer-shaped) now slot in as a third
  backend ``adaptmem_ft``, loading a local checkpoint from
  ``MEMPALACE_ADAPTMEM_PATH``. Local-first is preserved — nothing is
  downloaded; the path must already exist on the user's machine.

  The backend subclasses ``chromadb.api.types.EmbeddingFunction``
  (not the bare ``__call__`` + ``name()`` pattern the other two use),
  so ``Collection.query`` finds ``embed_query`` and does not silently
  fall back to the default embedder — the trap documented at
  ``mempalace/embedding.py:110-131``. ``name()`` returns ``"default"``
  so an existing 384-dim MiniLM palace accepts queries from this EF
  without an embedding-function-name rejection (a different vector
  space still requires ``rebuild-index``).

  The model loads lazily on first ``__call__`` (import-safe, cheap to
  construct) with a helpful install error if ``sentence_transformers``
  is absent. Off by default — selecting it is a deliberate user
  choice, never a silent fallback.

  Note: the adaptmem ``kaggle_bundle_bi/ft-300-base`` export is
  config + tokenizer only (no weight file), so it is not a loadable
  checkpoint as-is; the smoke test skips until a complete checkpoint
  lands. Tracked on the adaptmem side.

  *Tests:* 19 + 1 opt-in smoke — tests/test_adaptmem_ft.py (EmbeddingFunction-subclass identity / embed_query presence, name()=='default' spoof, lazy load on first encode call, MEMPALACE_ADAPTMEM_PATH resolution from env→config→None, dispatch from get_embedding_function, sentence_transformers lazy-import error message, device resolution, class-cache isinstance stability; smoke test loads the real checkpoint when a complete one is present, skips gracefully on the config+tokenizer-only ft-300-base export)
  *Files:* `mempalace/embedding.py`, `mempalace/config.py`, `tests/test_adaptmem_ft.py`


## [2026-05-28]


### Added


- **scripts/maintain-fork-changes.py + ship-prep step 1: resolve commit:HEAD placeholders and de-dup yaml entries (#316)** ([`9060e09`](https://github.com/techempower-org/mempalace/commit/9060e09))
  Two mechanical cleanups that the rebase chain landing #311 / #312
  / #314 / #315 surfaced as recurring drift, now bundled into a
  reusable script and wired into ``scripts/ship-prep.sh`` as
  step 1:

  1. **commit:HEAD resolution.** Authors write ``commit: HEAD`` on
     the PR branch because the squash-merge SHA isn't known yet.
     Nothing in the existing flow rewrites the placeholder
     post-merge, so the rendered ``FORK_CHANGELOG.md`` accumulates
     broken ``[HEAD](commit/HEAD)`` links. The pass scans each
     entry's text for ``#NN`` references and looks up the closing
     commit via ``git log`` matching priority order: closes/fixes >
     trailing ``(#N)`` in subject > any mention. Highest priority
     wins; entries without a resolvable ``#NN`` are left alone.

  2. **De-duplication by ``id:``**. Long rebase chains (e.g. #310
     rebased over #309 → #314 → #315) re-insert the same entry
     each iteration if the conflict resolution takes ``--ours`` on
     the yaml. The pass keeps the first occurrence and drops the
     rest, reporting what it removed.

  Both passes are idempotent — running on a clean tree produces
  no diff. ``--check`` mode reports drift without writing.
  ``--no-resolve-head`` / ``--no-dedup`` opt-outs cover the case
  where the author wants the raw current state.

  ``scripts/ship-prep.sh`` (#312) now runs this as step 1 so the
  check-docs run that closes the chain catches any drift the
  maintenance pass missed.

  *Tests:* 10 — tests/test_maintain_fork_changes.py (dedup drops second occurrence + idempotent on clean yaml + handles three copies, resolve_head replaces when match found + leaves when no match + dry-run + picks first resolvable in window + first wins when multiple match + indentation preserved, build_issue_to_sha respects closing-phrase priority)
  *Files:* `scripts/maintain-fork-changes.py`, `scripts/ship-prep.sh`, `tests/test_maintain_fork_changes.py`


- **scripts/ship-prep.sh — one command bumps README test count and runs all three doc renderers (#312)** ([`4677db8`](https://github.com/techempower-org/mempalace/commit/4677db8))
  Every fork-ahead PR has needed the same hand-driven dance after a
  rebase: bump ``README.md``'s "<N> tests pass on ``main``" phrase,
  run ``scripts/render-docs.py --target all``, run
  ``scripts/render-llms-full.py``, run ``scripts/render-api-docs.py``,
  then ``scripts/check-docs.sh`` to verify. Five steps, four scripts,
  one ``sed``. ``scripts/ship-prep.sh`` bundles them.

  The script's pytest-discovery follows the same fallback chain
  ``scripts/check-docs.sh`` uses (#311 — repo venv, then main
  checkout's venv via ``git rev-parse --git-common-dir``, then
  PATH), so it works from a worktree without an activated
  environment. The test-count bump is idempotent — no-op if the
  number is already correct — so re-running after a follow-up
  commit is safe.

  ``--no-check`` skips the trailing ``check-docs.sh`` verification
  for the case where you intentionally want to inspect the
  regenerated diff before re-running checks.

  *Files:* `scripts/ship-prep.sh`


- **mempalace_search MCP input schema accepts fusion_mode (convex|rrf) and forwards to search_memories (#302)** ([`f753ec4`](https://github.com/techempower-org/mempalace/commit/f753ec4))
  #162 / PR #295 added ``fusion_mode`` to ``search_memories()`` with
  ``"convex"`` default and ``"rrf"`` opt-in, validated by the
  ``_FUSION_RANKERS`` registry. palace-daemon#105 adds the same
  parameter to its ``/search/hybrid`` HTTP surface so daemon-fronted
  callers can A/B at production scale. But the MCP boundary in
  ``mempalace/mcp_server.py`` whitelists callable arguments against
  the declared ``input_schema`` ``properties`` — and ``fusion_mode``
  wasn't in the list. Daemon-forwarded values were silently dropped
  before reaching ``search_memories``, and the end-to-end A/B never
  worked.

  This change adds ``fusion_mode`` to the ``mempalace_search``
  input schema (enum ``["convex", "rrf"]``, mirroring
  ``candidate_strategy``'s shape), threads the parameter through
  ``tool_search`` into the ``search_memories()`` call, and surfaces
  it on the ``trace`` dict alongside ``candidate_strategy`` /
  ``sources`` when ``include_trace=true``. The default stays
  ``"convex"`` — same default as ``search_memories``' own signature,
  so unmodified callers see no behavior change.

  Three unit tests cover the kwarg path: ``fusion_mode`` reaches
  ``search_memories`` with the default, the explicit value passes
  through, and the MCP whitelist via ``handle_request`` accepts the
  arg rather than returning ``-32602 Unknown parameter`` (the bug
  this issue was filed to fix).

  *Tests:* 3 — tests/test_mcp_server.py (fusion_mode forwarded to search_memories incl. convex default + rrf override, fusion_mode survives MCP whitelist via handle_request, schema advertises both modes in enum)
  *Files:* `mempalace/mcp_server.py`, `tests/test_mcp_server.py`


- **mempalace why + tunnels — explain a drawer + inventory cross-wing tunnels (slice of #191)** ([`fdcd0b4`](https://github.com/techempower-org/mempalace/commit/fdcd0b4))
  Two more verbs join the daemon-fast-path family started by
  ``tags`` / ``overlap`` / ``list`` / ``move`` / ``stats`` /
  ``cypher`` / ``graph``. Same shape: daemon-only, ``--format=table``
  (default) or ``--format=json`` / ``--json``, sibling failure-mode
  exit codes (1 for daemon-down or unreachable, 2 for input
  validation or inner-error envelopes).

  ``mempalace why <drawer_id>`` answers "why would this drawer
  surface?" by composing three read-only daemon calls into one
  report — no ``searcher.py`` changes, pure orchestration over
  existing read paths. (1) ``mempalace_get_drawer`` for the wing,
  room, tag set, and content snippet. (2) A read-only Cypher hop
  against AGE for the drawer's ``:MENTIONS``-Entity edges, top-N
  by mention count (``--entities``, default 10) — the drawer ID
  is sanitized through ``sanitize_kg_value`` and inlined as a
  Cypher literal because the daemon's ``/cypher`` endpoint accepts
  only ``{cypher, graph}``. (3) ``mempalace_search`` keyed on the
  drawer's own first non-blank paragraph for the nearest semantic
  neighbors (``--neighbors``, default 5); the drawer itself is
  filtered out (self-distance 0). A 500 on the entities hop (AGE
  not configured on a chroma-only backend) degrades to an empty
  MENTIONS block — the report still renders. The minimum-viable
  "debugging lens" for retrieval calibration work: see *where* a
  drawer lives, *what* it links to in the KG, and *what siblings*
  it sits next to in vector space — all without standing up a
  notebook.

  ``mempalace tunnels [--wing W] [--passive]`` wraps the existing
  ``mempalace_list_tunnels`` MCP tool. Default returns explicit
  tunnels only (the agent-wired records at
  ``~/.mempalace/tunnels.json``); ``--passive`` opts in to the
  inferred passive overlap (rooms appearing in 2+ wings,
  computed from ``graph_stats`` per issue #75's
  explicit/passive merge). ``--wing W`` filters to tunnels
  touching one wing. The daemon already had this read path
  exposed via MCP; the missing piece was the CLI surface —
  previously you had to call ``stats`` and grep, or hit the
  MCP endpoint directly with curl.

  Slice of #191 (Polished CLI experience). No upstream PR yet;
  both verbs depend on daemon-side state (``mempalace_list_tags``,
  ``mempalace_list_tunnels``, ``/cypher``, ``mempalace_search``)
  that upstream doesn't have, so they ship fork-only until either
  the daemon merges or there's a generic local-palace adapter.

  *Tests:* 36 — tests/test_cli_why.py (three-block report with location/MENTIONS/NEIGHBORS rendering, self-drawer filtered from neighbors, JSON envelope shape, get_drawer + /cypher + mempalace_search composition with drawer-id-as-literal Cypher, /cypher 500 degrades to empty entities not failure, --neighbors/--entities limits, missing/whitespace drawer_id rejection, daemon-down/unreachable + drawer-not-found + search-down exit codes, argparse wiring incl. --neighbors negative rejection); tests/test_cli_tunnels.py (table with kind column, empty payload, --wing scope label in header, --passive opts in mixed kinds, JSON pass-through, --wing/--passive forwarding to mempalace_list_tunnels arguments, daemon-down + inner-error exit codes, argparse wiring)
  *Files:* `mempalace/cli.py`, `tests/test_cli_why.py`, `tests/test_cli_tunnels.py`


- **RRF vs convex-blend rerank — A/B measurement on our corpus (#162)** ([`ea5d567`](https://github.com/techempower-org/mempalace/commit/ea5d567))
  Closes the measurement promised by #162 (the harness landed
  in #247 — this PR runs it). Adds a self-contained ``--mine-corpus``
  mode to ``scripts/eval_fusion_ab.py`` that mines the named
  directory into a fresh local ChromaDB palace and runs the
  convex-vs-RRF A/B against it. Doesn't touch the production daemon
  or share GPU capacity with real callers; the prior
  ``--i-know-the-backfill-is-done`` gate stays on the
  ``--palace-path`` mode for future daemon-side wiring.

  The probe-set loader now accepts both the v2 dict shape
  (``{"_meta": ..., "probes": [{query, expected, why}, ...]}``,
  which the only checked-in probe file ``scripts/probes_v2_git_derived.json``
  uses) and the legacy list-of-lists shape. This matches the
  multi-encoder eval harness's loader so probe sets are
  interchangeable between the two.

  Findings + per-probe data in
  ``docs/research/2026-05-28-rrf-vs-hybrid-rerank-ab.md``
  (the human-readable summary) and the companion ``.json`` (raw
  ranks + deltas for follow-up analysis). **One-line:** RRF
  underperforms the convex blend on this corpus — MRR 0.4075 →
  0.3758 (−0.0318), Recall@10 52% → 47% (−5 pp), 20 regressions
  to 10 improvements. The convex blend's vector-heavy weighting
  (0.6/0.4) is doing real work; RRF's score-scale-agnostic
  treatment loses strong vector signal in the rank-1-under-convex
  cases. Convex stays the default; ``fusion_mode="rrf"`` stays
  shipping as the explicit opt-in for callers who want it.

  Not in scope:

  * Running against the production palace. The daemon's
    ``/search/hybrid`` hard-codes ``candidate_strategy="hybrid"``
    and doesn't forward a ``fusion_mode`` body field, so RRF can't
    be driven remotely today. Filed forward as a palace-daemon
    change if the A/B result motivates it.
  * Sweeping the RRF ``k`` smoothing constant. Default 60 (Cormack
    2009); a sweep is a follow-up if RRF is competitive enough to
    be worth refining.

  *Tests:* 29 — tests/test_eval_fusion_ab.py (probe-loader accepts v2 dict + legacy list shapes, rejects scalars and dicts-without-probes-list; main rejects --mine-corpus + --palace-path together; main refuses --palace-path without --i-know-the-backfill-is-done; pre-existing run-orchestration + scoring-math tests retained)
  *Files:* `scripts/eval_fusion_ab.py`, `tests/test_eval_fusion_ab.py`, `docs/research/2026-05-28-rrf-vs-hybrid-rerank-ab.md`, `docs/research/2026-05-28-rrf-vs-hybrid-rerank-ab.json`


- **KG triples gain SPOC context slot + worker auto-derives valid_from from drawer metadata (#161)** ([`b87ce05`](https://github.com/techempower-org/mempalace/commit/b87ce05))
  KG triples now carry a fourth axis — ``context`` — that anchors a
  fact to where it was witnessed (e.g. ``drawer:abc123``,
  ``conversation:2026-05-28``). The ``add_triple`` write path on the
  AGE backend stores it as a property on the ``RELATION`` edge; every
  read path (``query_triples``, ``query_entity``, ``query_relationship``,
  ``timeline``) surfaces it in the result dict. Triples written
  before this slot existed read back with ``context=None``, so
  consumers don't need a missing-key check.

  The async KG-extraction worker (``kg_triple_worker.py``) now:

  * **Anchors every auto-extracted triple** to its witnessing drawer
    via ``context=f"drawer:{drawer_id}"`` — the SPOC fourth axis is
    always populated on auto-derived facts.
  * **Auto-derives ``valid_from``** from the drawer's metadata
    when the LLM extractor doesn't supply one. Priority order is
    ``timestamp`` (sweeper / convo_miner) → ``filed_at`` (legacy diary)
    → ``session_created_at`` (opencode adapter); first non-empty
    wins. Missing keys leave ``valid_from`` open, which read paths
    already treat as "active since forever."
  * **Defers to the extractor** when it does emit an explicit
    ``valid_from`` — a date the LLM parsed out of the prose
    ("starting May 2025") is more specific than the drawer's
    authored time and takes precedence.

  The MCP-tool surface grew matching parameters:

  * ``mempalace_kg_add`` accepts ``context`` (AGE backend stores;
    SQLite silently ignores so callers don't need to branch on
    backend).
  * ``mempalace_kg_timeline`` accepts ``as_of`` and validates it
    through the same ISO-8601 gate as ``mempalace_kg_query``. The
    accepted value round-trips in the response so callers can echo
    the temporal slice.

  No AGE schema migration was needed — the slot is just an
  additional property on existing edges. Triples written before this
  change continue to read back cleanly with ``context=None``.

  *Tests:* 20 — tests/test_kg_triple_worker.py (context-cypher inclusion/omission, `_derive_valid_from` priority/None paths, worker anchors context=drawer:id, derives valid_from from metadata timestamp, extractor valid_from wins over drawer timestamp, missing timestamp writes open valid_from); tests/test_knowledge_graph_age.py (add_triple persists context, optional/omitted, query_entity returns context, timeline with as_of, timeline without entity respects as_of, timeline returns context field); tests/test_mcp_server.py (kg_timeline rejects invalid as_of, includes as_of in response, default omits as_of, kg_add rejects context with null bytes)
  *Files:* `mempalace/knowledge_graph_age.py`, `mempalace/kg_triple_worker.py`, `mempalace/mcp_server.py`, `tests/test_knowledge_graph_age.py`, `tests/test_kg_triple_worker.py`, `tests/test_mcp_server.py`


### Changed


- **README.md landscape table — refresh upstream MemPalace star count from ~23K → ~53K (current 2026-05-28)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  The verbatim-first landscape table in README.md cited MemPalace
  upstream as "~23K stars" — stale since 2026-04. ``gh api
  /repos/MemPalace/mempalace`` returns 52,993 stars / 6,995 forks
  on 2026-05-28; refreshing to "~53K stars (upstream, 2026-05-28)"
  with the explicit reading date so future drift is visible.

  Other systems in the same landscape table also carry star counts
  (89K claude-mem, 48K Mem0, 22.8K Zep, etc.); they're not refreshed
  in this PR because each requires its own API call and verification
  against the system's actual repo. A periodic refresh script would
  be the principled fix — out of scope here.

  *Tests:* 8 — tests/test_cli_daemon.py (cmd_wakeup: routes-to-daemon-when-strict, forwards-wing-argument, local-path-when-palace-arg-given, daemon-error-exits-nonzero; cmd_mined: routes-to-daemon-when-strict, forwards-wing-and-limit, json-passthrough, daemon-error-exits-nonzero)
  *Files:* `README.md`


- **README.md + docs/ECOSYSTEM.md — soften 'engram-2 17% E2E QA' framing per the 2026-05-24 research doc's unsubstantiated finding (#319)** ([`ddf00b4`](https://github.com/techempower-org/mempalace/commit/ddf00b4))
  Three docs referenced the engram-2 "17% E2E QA for MemPalace"
  attribution with inconsistent framing:

  - ``README.md:163`` treated it as a critique we're answering.
  - ``docs/ECOSYSTEM.md:45`` stated it as a factual claim engram-2
    makes.
  - ``docs/research/2026-05-24-memory-system-benchmarks.md:215``
    documented that the 17% attribution to engram-2 is **not
    substantiated** in their published materials — what engram-2
    actually published is a ~17-point gap between their own LoCoMo
    score (74.5%) and SOTA (91.7%), attributed to the answerer model.

  The 2026-05-24 doc is the more recent and more carefully sourced;
  README + ECOSYSTEM.md predated the fact-check. This PR adopts the
  2026-05-24 doc as source-of-truth:

  - ``README.md`` "Active investigations" reframes the entry as
    "End-to-end QA measurement on the post-structural-fix palace" —
    the corpus-shape pathology that prompted #168 is real and the
    structural fix closed it on our corpus; the deliverable becomes
    a positive measurement rather than a rebuttal.
  - ``docs/ECOSYSTEM.md`` describes what engram-2 actually published
    and cross-links the research doc for readers wanting more.

  #168 itself stays open — the deliverable (publish E2E numbers at
  ``notebook/data/cat9-postmigrate-e2e/REPORT.md``) is unchanged.
  Only the framing of what the numbers are answering changes.

  *Files:* `README.md`, `docs/ECOSYSTEM.md`


### Fixed


- **kg_llm_extractor rewrites AGE dollar-quote tag in triples so drawers indexing palace source code don't fail at add_triple (#313)** ([`3fb9428`](https://github.com/techempower-org/mempalace/commit/3fb9428))
  Drawers indexing palace-daemon / mempalace source code contain
  ``mp_age_q`` verbatim (the AGE dollar-quote tag the cypher
  wrapper uses to delimit its outer SQL literal). When the LLM
  extracted triples about those drawers — e.g. subject="LINE 1",
  predicate="select", object="* FROM cypher($1, $mp_age_q$" — the
  triple's text carried the tag substring straight to
  ``_cypher_literal``, which raised ``Cypher literal contains the
  AGE dollar-quote tag 'mp_age_q'; reject upstream in the
  sanitizer.`` The drawer's KG presence was incomplete and the
  worker logged a warning per failed write.

  The error message itself flagged the fix location ("reject
  upstream in the sanitizer"). This change adds a substring
  rewrite at ``_validate`` — the boundary where the LLM hands
  triples back — replacing ``mp_age_q`` with ``MP_AGE_Q_LIT``.
  The case-sensitive substring check in ``_cypher_literal`` no
  longer fires on the rewritten value (Python's ``in`` operator
  is case-sensitive). Predicate-normalization happens before the
  rewrite, so the lowercased predicate's tag substring is the
  one that gets caught and the final predicate ends up with the
  upper-case placeholder — readable, KG-queryable, safe.

  The roundtrip test (``test_validate_output_survives_cypher_literal``)
  proves the end-to-end fix: a triple whose object is the verbatim
  ``_AGE_DQ_TAG = "mp_age_q"`` source line now passes through
  ``_cypher_literal`` for all three fields without raising.

  *Tests:* 6 — tests/test_kg_extractor.py (rewrites subject + object + predicate, leaves clean triples unchanged, handles multiple occurrences, end-to-end roundtrip survives _cypher_literal)
  *Files:* `mempalace/kg_llm_extractor.py`, `tests/test_kg_extractor.py`


- **scripts/check-docs.sh finds pytest via main checkout when run from a worktree, fails hard instead of silently skipping test-count check (#311)** ([`1d19a8b`](https://github.com/techempower-org/mempalace/commit/1d19a8b))
  Working a fork-ahead PR in a worktree (the standard pattern per
  CLAUDE.md), ``bash scripts/check-docs.sh`` reported "docs clean"
  even when the README test count was stale — because ``REPO_ROOT``
  resolves to the worktree directory which has no ``.venv``,
  ``command -v pytest`` finds nothing in a fresh shell, and step 1
  silently exits via the ``warn "no pytest available — skipping"``
  branch. CI then failed the same check on push (CI installs deps
  fresh, so ``pytest`` is on PATH there).

  The fallback chain is now: ``$REPO_ROOT/.venv/bin/pytest`` →
  ``$(git rev-parse --git-common-dir)/../.venv/bin/pytest`` (the
  main checkout's venv, found via the worktree's git common dir)
  → ``$(command -v pytest)``. Missing pytest in all three locations
  now fails hard with an install hint instead of warning-and-skipping;
  a silent skip lets stale test counts reach CI, and re-running the
  check in CI to discover this is a worse signal than failing
  locally with a clear remediation.

  *Files:* `scripts/check-docs.sh`


- **kg_triple_worker retries add_triple within-worker on transient psycopg errors instead of abandoning to lease-reclaim (#298)** ([`36c0b02`](https://github.com/techempower-org/mempalace/commit/36c0b02))
  When postgres dropped a connection mid-``add_triple`` (network
  blip, OOM-restart, statement-timeout fire) the worker would
  surface the exception, mark the drawer's queue row in the
  ``claimed-but-not-completed`` state, and abandon the in-flight
  triples. The drawer would then wait for the 15-minute
  ``CLAIM_LEASE_SECONDS`` window to expire (PR #277) before any
  worker re-claimed it. Lease-reclaim is the correct shape for
  permanently-dead workers, not transient connection blips on a
  live worker.

  This change wraps the cypher execute in a small retry helper —
  :func:`_execute_with_retry` — that catches the two psycopg error
  families that fire on dropped connections (``OperationalError``,
  ``InterfaceError``) and retries with linear backoff (default
  2s, 4s, 6s; 12-second upper bound) before giving up. Other
  exceptions (cypher syntax errors, ``_cypher_literal`` rejects,
  ``DataError`` from a bad value) propagate on the first attempt —
  retrying those would mask bugs and burn time.

  Tuning knob: ``PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS`` env var
  (default 3). The hard floor stays the lease-reclaim path — if
  every retry fails, the drawer still survives via the dead-worker
  reclaim that PR #277 provides.

  Observed in production 2026-05-28 09:59 PDT: postgres
  OOM-killed by its cgroup memory cap (tracked separately at
  techempower-org/familiar.realm.watch#50). Six in-flight triples
  on a single drawer were abandoned; the drawer recovered ~15
  minutes later via lease-reclaim. With this change the recovery
  would have been ~12 seconds.

  *Tests:* 6 — tests/test_kg_triple_worker.py (succeeds first attempt, recovers after OperationalError, recovers after InterfaceError, raises after max attempts, does not retry non-transient ValueErrors, env override PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS)
  *Files:* `mempalace/kg_triple_worker.py`, `tests/test_kg_triple_worker.py`


- **mempalace_kg_stats returns structured backend-unavailable envelope on transient psycopg failures (#299)** ([`8fd0b01`](https://github.com/techempower-org/mempalace/commit/8fd0b01))
  Observed in production 2026-05-28 09:59 PDT (the palace host): postgres
  OOM-killed under writethrough load. The `mempalace_kg_stats` MCP
  tool propagated the raw `psycopg.OperationalError` to the
  envelope as `Tool error in mempalace_kg_stats` — an opaque
  -32000 internal error to the caller, with no signal that
  "retry in a moment" is the right response.

  Wraps `tool_kg_stats` with a try/except that catches the two
  psycopg families that fire on dropped connections
  (`OperationalError`, `InterfaceError`) and returns
  `{"error": "backend_unavailable", "detail": "...", "retryable": true}`.
  Other exceptions (cypher syntax, value validation, schema
  mismatch) still propagate — those are bugs, not transient
  backend state, and "retryable" would mask them.

  Transient-error classifier broken out as
  `_is_transient_postgres_error()` so other MCP tools can adopt
  the shape without re-implementing the family check. Broader
  `_call_kg` refactor left as a follow-up — the smallest-blast-
  radius fix is the right shape while
  techempower-org/familiar.realm.watch#50 (raise postgres
  MemoryMax cap) is being addressed.

  *Tests:* 3 — tests/test_mcp_server.py (psycopg.OperationalError surfaces structured envelope, psycopg.InterfaceError same, non-transient ValueError propagates)
  *Files:* `mempalace/mcp_server.py`, `tests/test_mcp_server.py`


## [2026-05-27]


### Added


- **mempalace bulk-move — multi-drawer metadata relocation by source wing/room (#191)** ([`6d7308d`](https://github.com/techempower-org/mempalace/commit/6d7308d))
  ``mempalace bulk-move --wing W --room R --to-wing W2 --to-room R2``
  is the multi-drawer complement to ``move``. It selects every drawer
  matching a source wing/room via offset-paginated ``GET /list`` and
  PATCHes each match to a target wing/room. As with ``move``, the
  verbatim-always principle forbids touching drawer text — there is
  **no ``--content`` flag**, and the parser rejects it.

  The safety model is deliberately conservative because the command
  mutates many drawers at once:

  * a **source filter is required** — at least one of ``--wing`` /
    ``--room`` — so it can never operate on the whole palace by
    accident (exit 2 if absent);
  * a **target is required** — at least one of ``--to-wing`` /
    ``--to-room`` (exit 2 if absent);
  * **dry-run is the default** — without ``--apply`` it prints a
    per-drawer ``cur → target`` preview and sends zero PATCH calls;
  * ``--apply`` **prompts for confirmation on a TTY** (skip with
    ``--yes``) and **refuses to run unattended** — non-TTY or
    ``--json`` without ``--yes`` exits 2 — so a pipeline can't
    silently mass-mutate the palace;
  * one drawer's PATCH failing **never aborts the batch** — failures
    are collected and reported (``moved N, failed M`` with the failed
    ids), and the process exits 2 if any failed.

  Failure modes mirror the ``list`` / ``move`` sibling family:
  daemon unreachable / 404 / 401 / 403 during listing → exit 1;
  missing selection or target, or any PATCH failure → exit 2;
  ``--format=json`` emits a structured ``{matched, dry_run, moved,
  failed, source, target}`` envelope.

  *Tests:* 23 — tests/test_cli_bulk_move.py (validation of required source filter and target, dry-run default with no-PATCH assertion, --apply+--yes happy path, TTY prompt accept/decline, non-TTY/json refusal without --yes, partial-failure continue+report, DaemonError during PATCH, pagination across multiple /list pages, list-failure exit 1, inner-error exit 2, json envelope shapes, argparse wiring incl. --content rejection)
  *Files:* `mempalace/cli.py`, `tests/test_cli_bulk_move.py`


## [2026-05-26]


### Added


- **mempalace move — fast direct-to-daemon single-drawer wing/room relocation (#191)** ([`b46c893`](https://github.com/techempower-org/mempalace/commit/b46c893))
  ``mempalace move <drawer_id> --wing W --room R`` relocates a
  single drawer to a different wing/room. It is the single-drawer
  complement to the existing bulk ``rename-wing``, and the next
  slice of the polished-CLI work after the analytics quartet
  (list / graph / cypher / stats).

  The command wraps the daemon's ``PATCH /memory/{drawer_id}``
  route — one network hop, no AGE locks. It sends only the
  supplied ``wing`` / ``room`` keys; at least one is required. An
  empty PATCH is an ambiguous no-op the daemon would reject with a
  400, so ``move`` refuses it client-side (exit 2) and sends no
  request at all.

  There is deliberately **no ``--content`` flag**, even though the
  daemon route accepts content edits. The fork's verbatim-always
  principle forbids the human CLI from ever mutating stored drawer
  text — ``move`` relocates metadata only. The parser rejects
  ``--content`` outright, and a test guards that contract.

  Output mirrors the sibling fast-daemon commands:
  ``--format=table`` (default) prints an old→new confirmation
  (unchanged fields are marked ``(unchanged)`` since the daemon's
  update response carries only the new values, and there's no
  cheap single-drawer GET route to read the prior ones);
  ``--json`` / ``--format=json`` passes the daemon envelope
  through unchanged. The X-API-Key header is sent the same way as
  the other REST commands.

  Failure modes match the
  ``cmd_list``/``cmd_graph``/``cmd_cypher``/``cmd_stats`` family:
  daemon unreachable / 404 / 401 / 403 → exit 1; an inner-error
  envelope (``success=False`` — drawer not found or a
  sanitize/validation failure) → exit 2; a missing
  ``PALACE_DAEMON_URL`` → exit 2.

  *Tests:* 24 — tests/test_cli_move.py (flag propagation for --wing/--room/both, drawer_id in URL path, table+json output, missing-both-flags refusal without PATCH, daemon-down across unreachable/404/401/403/inner-error, parser acceptance incl. rejection of --content)
  *Files:* `mempalace/cli.py`, `tests/test_cli_move.py`


- **mempalace cypher — read-only Cypher query CLI (#191)** ([`32a41b1`](https://github.com/techempower-org/mempalace/commit/32a41b1))
  A new ``mempalace cypher`` subcommand — the arbitrary-walk escape
  hatch that composes with the snapshot view shipped in
  ``mempalace graph``. Wraps the palace daemon's
  ``POST /cypher`` endpoint, which runs the supplied query against
  Apache AGE on the postgres backend inside a ``READ ONLY``
  transaction (write verbs are rejected server-side with SQLSTATE
  25006 → HTTP 403). The CLI does **not** re-implement a
  client-side blocklist of write verbs — that would drift; the
  daemon is the source of truth for what is read-only.

  Flags: positional ``QUERY`` (required), ``--graph`` (default
  ``mempalace_kg``), ``--format table|json|csv``, ``--limit N``
  (advisory hint only — the daemon's ``statement_timeout`` from PR
  #228 is the real ceiling for runaway queries).

  Failure modes mirror ``cmd_list`` / ``cmd_graph`` with one
  addition for the read-only contract. Daemon-unreachable
  (``DaemonError`` from timeout or network failure) prints a
  stderr hint and exits 1. Non-2xx HTTP statuses are classified
  through a tri-state return: ``403`` triggers a friendly
  ``"this endpoint is read-only; rewrite as MATCH/RETURN"`` hint
  and exits 2; ``401``/``404``/``503`` exit 1 with the generic
  unreachable message. An inner-error envelope from the daemon
  (``{"error": "..."}`` with no ``rows`` / ``data``) exits 2 — but
  a response carrying *both* ``rows`` and an ``error`` field is
  treated as success, since the rows present mean the query did
  run (defensive against deprecation-warning chatter).

  Empty / whitespace-only queries exit 2 without contacting the
  daemon at all — instant feedback, zero daemon load.

  No new MCP tool is added — the AI path already drives AGE via
  the daemon's ``POST /cypher`` directly. This bridges operators
  and scripts to the same endpoint with structured output and
  sane exit codes.

  Slice of the polished-CLI umbrella issue #191, building on the
  ``mempalace list`` (cli-list-drawer-browser) and
  ``mempalace graph`` (cli-graph-kg-snapshot) slices.

  *Tests:* 21 — tests/test_cli_cypher.py (flag propagation, three formats, empty rows, daemon-down + 403 read-only hint)
  *Files:* `mempalace/cli.py`, `tests/test_cli_cypher.py`


- **mempalace graph — fast direct-to-daemon KG structural snapshot (#191)** ([`499f42d`](https://github.com/techempower-org/mempalace/commit/499f42d))
  A new ``mempalace graph`` subcommand — the structural counterpart
  to ``mempalace list``. Wraps the palace daemon's ``GET /graph?limit=``
  endpoint, which returns a pre-aggregated palace shape (wings,
  rooms, passive tunnels) plus a KG slice (top-N entities, sample
  RELATION/MENTIONS triples, kg_stats with global totals).

  Read-only, safe to run during backfill — the daemon assembles
  the snapshot from pre-aggregated tables, not from a live AGE
  Cypher walk. Recall-preserving by design: ``--limit`` only caps
  the KG entity sample (and 2x for MENTIONS triples per the
  daemon's openapi spec); wings, rooms, and tunnels always ship
  in full.

  Flags: ``--limit N`` (default 500, sanity-clamped to [1, 50000]
  to match the daemon's hard ceiling), ``--format table|full|json``.
  ``table`` is the default summary view — palace structure block
  (wing/room/tunnel/drawer counts) + top-10 wings by drawer count +
  KG stats + sample entities and triples. ``full`` enumerates every
  wing, every room breakdown, every tunnel, and every sampled
  entity/triple/mention with no truncation — useful for piping
  into ``grep`` or further analysis. ``json`` mirrors the daemon's
  response shape exactly (``wings``, ``rooms``, ``tunnels``,
  ``kg_entities``, ``kg_triples``, ``kg_mentions``, ``kg_stats``).

  Daemon-unreachable (``DaemonError`` from timeout or network
  failure, or ``_call_daemon_rest`` returning ``None`` on 404/401/403)
  prints a stderr hint and exits 1, matching the cmd_list /
  cmd_status fallback. With ``--format json`` the failure surfaces
  as a structured envelope on stdout so machine callers get a
  parseable shape. An ``error`` payload from the daemon with no
  structural keys (e.g. ``palace_unavailable``) exits 2 to match
  the same contract.

  No new MCP tool is added — the AI path can already query AGE
  directly via ``POST /cypher`` for finer-grained graph walks.
  This bridges operators and scripts to the same pre-aggregated
  snapshot the daemon already serves.

  Slice of the polished-CLI umbrella issue #191, building on the
  ``mempalace list`` slice (cli-list-drawer-browser).

  *Tests:* 16 — tests/test_cli_graph.py (flag propagation, limit clamping, three formats, daemon-down fallback)
  *Files:* `mempalace/cli.py`, `tests/test_cli_graph.py`


- **mempalace list — fast direct-to-daemon drawer browser (#191)** ([`257137b`](https://github.com/techempower-org/mempalace/commit/257137b))
  A new ``mempalace list`` subcommand that wraps the palace daemon's
  ``GET /list`` REST endpoint (which itself wraps the existing
  ``mempalace_list_drawers`` MCP tool). Pure metadata browse — no
  ranking, no embedding, no exclusion. Recall-preserving by design:
  every drawer matching the optional ``--wing`` / ``--room`` filter
  is reachable via ``--offset``, and no drawer is dropped.

  This is the human/script counterpart to ``mempalace_list_drawers``;
  the AI path continues to use that MCP tool. **No new MCP tool is
  added** — the CLI just bridges agents and operators to the same
  underlying listing.

  Flags: ``--wing W`` / ``--room R`` (metadata filters), ``--limit N``
  (default 20, sanity-capped at 1000), ``--offset N`` (pagination),
  ``--format table|compact|full|json``. ``table`` is the default
  multi-line preview view; ``compact`` is one line per drawer for
  pipelines; ``full`` is labelled sections with no truncation;
  ``json`` mirrors the upstream tool shape.

  Daemon-unreachable (``DaemonError`` or ``_call_daemon_rest``
  returning ``None``) prints a stderr hint and exits 1, matching the
  cmd_status fallback and the graceful 401/403 handling added in
  850e08c. With ``--format json`` the failure surfaces as a
  structured envelope on stdout. An ``error`` payload from the
  daemon (e.g. ``palace_unavailable``) exits 2 to match the
  cmd_status contract.

  Slice of the polished-CLI umbrella issue #191. Read-only, safe
  during backfill.

  *Tests:* 18 — tests/test_cli_list.py (flag propagation, four formats, daemon-down fallback)
  *Files:* `mempalace/cli.py`, `tests/test_cli_list.py`


- **Recency decay weighting in search + mempalace prune --stale-days CLI (#158)** ([`558d327`](https://github.com/techempower-org/mempalace/commit/558d327))
  Two derivative-store extensions that sit *next to* the verbatim record,
  neither of which touches stored content.

  **Recency weighting.** ``search_memories`` can apply a small, bounded
  distance shift based on a drawer's age (``mempalace.recency``):
  exponential decay so a fresh drawer is nudged up, fading to half its
  boost after one half-life. The shift is capped (max 0.03 cosine-distance
  units, below the weakest closet-boost rung) so it can reorder neighbours
  but never push a relevant drawer out of the result set — 100% recall is
  preserved. A drawer with no parseable ``filed_at`` is treated as ageless
  (zero adjustment), never penalized. The signal ships **dark**: gated by
  ``PALACE_RECENCY_BOOST`` (default off, ``=1`` enables) so we A/B it on our
  own corpus before trusting it; half-life is tunable via
  ``PALACE_RECENCY_HALFLIFE_DAYS``. Read live, so the daemon picks up the
  toggle without a restart.

  **Prune CLI.** ``mempalace prune --stale-days N`` removes drawers older
  than N days from an optional ``--wing`` / ``--room`` scope. Because it
  destroys data on a *time* predicate rather than an explicit selection, it
  is **dry-run by default** — nothing is deleted unless ``--confirm`` is
  passed. Undated drawers are never pruned (we don't delete a drawer we
  can't date). Age is decided in Python (chromadb ``where=`` can't
  range-compare the ISO-timestamp string), then deletion is by explicit id
  list.

  Upstream tracks Weibull decay + a Tier-0 LLM rerank in
  MemPalace/mempalace#1032 (informational); the fork-side contribution is
  the independent prune CLI and the off-by-default recency knob. Fully
  local: no network, no external API, no telemetry.

  *Tests:* 20 — tests/test_recency_prune.py (age parsing, recency adjustment, searcher integration, prune CLI)
  *Files:* `mempalace/recency.py`, `mempalace/searcher.py`, `mempalace/cli.py`, `tests/test_recency_prune.py`


- **mempalace_rate_memory MCP tool + bounded rating signal in search ranking (#159)** ([`583536c`](https://github.com/techempower-org/mempalace/commit/583536c))
  A new ``mempalace_rate_memory(drawer_id, useful: bool)`` MCP tool lets
  an agent or user record whether a search result was helpful. The rating
  is stored as drawer *metadata* — two counters (``rating_useful`` /
  ``rating_not_useful``) accumulated via a metadata-only ``col.update``.
  The verbatim drawer content is never touched, honoring the
  verbatim-always principle: ratings live alongside the words, never
  inside them.

  ``search_memories`` reads the net rating (useful − not_useful) and
  applies a bounded, capped cosine-distance shift (``mempalace.ratings``:
  0.03 per net point, capped at ±0.12 — deliberately below the weakest
  closet-boost rung). A useful drawer moves up, an unhelpful one moves
  down, but the shift can only reorder neighbours — it can never push a
  relevant drawer out of the result set, so 100% recall is preserved.
  Each hit surfaces its ``rating_score`` for transparency. The signal is
  gated by ``PALACE_RATING_BOOST`` (default on; ``=0`` disables for A/B or
  debugging), read live so the daemon picks it up without a restart.

  Tier 1 (explicit ratings) only. Tier 2 (implicit echo/fizzle signals
  from issue #159) is deferred to a follow-up — kept out of this slice to
  stay small and focused. Fully local: no network, no external API, no
  telemetry.

  *Tests:* 22 — tests/test_rate_memory.py (ratings helpers, MCP tool, searcher integration)
  *Files:* `mempalace/ratings.py`, `mempalace/mcp_server.py`, `mempalace/searcher.py`, `tests/test_rate_memory.py`


- **RRF fusion mode + convex-vs-RRF A/B harness (#162)** ([`6c9d10c`](https://github.com/techempower-org/mempalace/commit/6c9d10c))
  ``search_memories`` gains a ``fusion_mode`` parameter selecting how the
  merged candidate pool is finally ranked: ``"convex"`` (default — the
  existing weighted vector+BM25 blend in ``_hybrid_rank``) or ``"rrf"``
  (Reciprocal Rank Fusion of the vector and BM25 rank orderings via the
  pure ``mempalace.rrf`` primitives). RRF fuses rank positions rather than
  blending incomparable cosine/Okapi score scales — the question #82 left
  untested when it found raw-vector RRF lift didn't survive the hybrid
  pipeline.

  ``scripts/eval_fusion_ab.py`` is the A/B apparatus: runs both pipelines
  over a probe set (same ``[query, expected, why]`` JSON format as the
  multi-encoder harness) and reports MRR / Recall@5 / Recall@10 plus
  per-probe rank deltas. The scoring math is pure and unit-tested; the
  live run is gated behind an explicit acknowledgement flag and DEFERRED
  until the KG backfill completes, since running it hits daemon ``/search``
  and steals GPU/daemon capacity. Honors
  ``feedback_test_retrieval_against_our_corpus`` — A/B on our corpus, not
  trusted from literature.

  *Tests:* tests/test_rrf_rank.py (13), tests/test_eval_fusion_ab.py (18)
  *Upstream:* [PR #247](https://github.com/MemPalace/mempalace/pull/247)
  *Files:* `mempalace/searcher.py`, `scripts/eval_fusion_ab.py`, `tests/test_rrf_rank.py`, `tests/test_eval_fusion_ab.py`


- **mempalace stats: add ROOMS breakdown (drawer count by room) to the dashboard** ([`1673465`](https://github.com/techempower-org/mempalace/commit/1673465))
  ``mempalace stats`` (#191, PR #193) surfaced drawer counts by wing
  but not by room — even though the daemon's ``/status/fast`` payload
  already returns both ``wings`` and ``rooms`` maps. The issue's
  analytics scope explicitly asks for "drawer count by wing/room".

  Add a ``ROOMS`` section to the human dashboard (mirroring the WINGS
  block's sorted bars + ``--top`` truncation) and a ``rooms`` key to
  the ``--json`` payload. Wings answer "which domains", rooms answer
  "which kinds of memory" — the canonical 7-room taxonomy
  (references, discoveries, architecture, problems, planning,
  sessions, decisions, plus diary/debugging). Zero extra daemon cost:
  rooms ride along in the same ``/status/fast`` response already
  fetched for the WINGS block. Degrades to "(no rooms)" against older
  daemons that omit the ``rooms`` key.

  *Tests:* 4 — test_cli_stats.py::TestCmdStatsDaemon::{test_renders_rooms_section,test_rooms_section_handles_missing_rooms,test_top_truncates_rooms} + rooms assertion in test_json_output_shape
  *Files:* `mempalace/cli.py`, `tests/test_cli_stats.py`


- **Calibrated confidence field on search results + Brier-score eval column** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  Surfaces an optional ``confidence`` field alongside each search hit:
  a calibrated probability that the hit is relevant, derived from the
  raw ``similarity`` via isotonic regression on a labeled probe set.
  The new ``mempalace/calibration.py`` provides a ``Calibrator``
  (sklearn isotonic when available, pure-python Pool-Adjacent-Violators
  fallback otherwise), JSON save/load, and the ``brier_score`` /
  ``expected_calibration_error`` scoring rules.

  ``search_memories`` loads the calibrator from a configured path
  (``calibration_path`` — env ``MEMPALACE_CALIBRATION_PATH`` or
  ``config.json``) and applies it after the hybrid re-rank. When no
  calibrator is configured or the file is missing, no ``confidence``
  field is emitted — the system never fakes a calibrated score, and
  callers already handle the absent key. Hits with ``similarity=None``
  (BM25-only / graph-source) carry no vector signal and so get no
  confidence. Default behavior is unchanged: calibration is opt-in.

  ``scripts/eval_multi_encoder_rrf.py`` gains a Brier-score + ECE
  column so future retrieval changes can be evaluated on calibration
  quality, not just rank quality (MRR/Recall). The column is only
  populated when a calibrator is configured; otherwise the eval prints
  a note rather than a misleading zero. Implements
  techempower-org/mempalace#167; analysis in
  docs/research/uncertainty-aware-retrieval.md.

  *Tests:* 30 — tests/test_calibration.py (27), tests/test_searcher_confidence.py (3), plus 3 in tests/test_config.py
  *Files:* `mempalace/calibration.py`, `mempalace/searcher.py`, `mempalace/config.py`, `scripts/eval_multi_encoder_rrf.py`, `tests/test_calibration.py`, `tests/test_searcher_confidence.py`, `tests/test_config.py`


- **Evaluation doc: curated-authority vs auto-mined separation (#202)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  ``docs/research/2026-05-26-multi-palace-separation.md`` — a
  principle-first evaluation companion to the engineering design at
  ``docs/designs/multi-palace-separation.md``. Frames the
  curated-authority-vs-auto-mined problem from upstream #1018
  (@kostadis), weighs five separation options against the fork's
  design principles (verbatim-always, entity-first, incremental-only,
  local-first) plus the codified read-surface-parity lesson from P8,
  and recommends collection-partitioning over multi-palace with
  read-surface parity as a schema invariant. Cites #169, #46, #76.
  Feeds the #169 Phase 1 input. Closes evaluation half of #202.

  *Files:* `docs/research/2026-05-26-multi-palace-separation.md`


### Changed


- **mempalace stats migrates to GET /stats REST + exposes graph/status sections (#191)** ([`ab056de`](https://github.com/techempower-org/mempalace/commit/ab056de))
  ``mempalace stats`` migrates from a 3-4-call MCP-tool fan-out
  (``mempalace_status`` + ``mempalace_kg_stats`` +
  ``mempalace_graph_stats`` + optional ``mempalace_list_tags``)
  to a single ``GET /stats`` REST hit. The unified envelope
  returns three blocks: ``kg`` (entities, triples,
  relationship_types), ``graph`` (rooms, tunnels, edges), and
  ``status`` (drawer counts, wings, rooms, protocol / AAAK text).
  One network hop instead of four — same data, faster.

  The slice also widens the analytics surface beyond the original
  issue spec. ``--section`` now accepts three real values plus
  ``all``:

  - ``--section=kg`` — knowledge graph counts. Useful for "how
    many entities/triples does the palace know" without scrolling
    past wing breakdowns.
  - ``--section=graph`` — the AGE graph's structural picture
    (room count, tunnel rooms shared by 2+ wings, edge totals,
    top tunnels). Useful for understanding cross-wing reach.
  - ``--section=status`` — wing/room drawer counts plus the
    canonical 7-room taxonomy footprint. Richer than ``mempalace
    status``, which uses ``/status/fast`` for health-only.
  - ``--section=all`` (default) — every block, in the same order
    as the dashboard before this change.

  ``--no-relationship-types`` suppresses the relationship_types
  list, which in production carries 1000+ entries and dominates
  the table render when scripting. Table mode replaces the list
  with the count; json mode swaps the list for
  ``{"relationship_types_count": N}``, keeping the daemon
  envelope contract intact for jq pipelines that need to know the
  count without parsing the array.

  ``--format=table|json`` is the canonical flag; ``--json``
  remains as a shorthand for backward compatibility. Table mode
  suppresses ``protocol`` and ``aaak_dialect`` (text blobs from
  the ``status`` block, not analytics); json mode passes them
  through so consumers piping to jq see every field the daemon
  emitted.

  ``--tags`` continues to fire an extra ``mempalace_list_tags``
  MCP call because ``/stats`` deliberately does not include the
  tag breakdown — tag counts can be 100K+ entries on a populated
  palace and don't belong in a fast-path summary.

  Failure modes now match the sibling
  ``cmd_list``/``cmd_graph``/``cmd_cypher`` family: daemon
  unreachable surfaces as exit 1 (changed from exit 2 under the
  multi-call implementation), 404/401/403 as exit 1, inner-error
  envelopes as exit 2, and a missing ``PALACE_DAEMON_URL`` as
  exit 2. The exit-code alignment is the only behavior change
  visible to scripts: ``stats`` now signals "daemon down" with
  the same exit code as ``list``/``graph``/``cypher``.

  Slice of #191.

  *Tests:* 32 — tests/test_cli_stats.py (flag propagation across all four --section values, table+json formats, empty/partial payloads, daemon-down across unreachable/404/401/403/inner-error)
  *Files:* `mempalace/cli.py`, `tests/test_cli_stats.py`


- **Formalize wing/room derivation order; demote entity detector to last-resort hint (#157)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  Document and enforce the derivation order for wing/room assignment
  as an explicit contract:
  ``cwd > transcript path > project directory hint > (optional) entity
  hint > unfiled``. This ratifies README Architectural Principle 2 —
  "derived hierarchy from unambiguous signals outperforms
  hand-classified hierarchy."

  Two new functions in ``hooks_cli.py`` make the contract concrete:
  ``derive_wing(transcript_path, project_dir=None, entity_hint=None)``
  wraps the existing cwd/transcript-path resolver
  (``_wing_from_transcript_path``) and adds the project-directory hint
  and a last-resort entity hint; ``derive_room(content, room_hint=None,
  entity_hint=None)`` mirrors the contract for the room axis over the
  canonical 7-room taxonomy.

  The entity detector is demoted from a gate to a *hint, never a gate*:
  it is the last branch in both functions, reached only when every
  unambiguous signal above it is absent, and a confident entity match
  can never override a cwd / transcript-path / project-directory signal.
  The room result stays FK-safe (always a canonical room). New design
  doc at ``docs/designs/hierarchy-derivation-order.md``; 11 unit tests
  pin the priority order on synthetic inputs (no live palace/daemon).

  *Tests:* 11 — tests/test_hooks_cli.py (derive_wing/derive_room priority-order suite)
  *Files:* `mempalace/hooks_cli.py`, `tests/test_hooks_cli.py`, `docs/designs/hierarchy-derivation-order.md`


### Fixed


- **Apply AGE statement_timeout in same transaction as cypher() (PR #228 follow-up)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  The PR #228 hotfix added ``SET LOCAL statement_timeout = '3s'`` to
  ``_graph_expand_from_entities`` but ran it as a bare ``execute()``
  under ``conn.autocommit = True``. With autocommit, each
  ``execute()`` runs in its own implicit transaction — so the
  ``SET LOCAL`` ended immediately and the next ``cypher()`` call
  opened a fresh transaction at the session default of 0. Result:
  2026-05-26 prod saw 16 AGE backends running 5+ minutes each. JP
  mitigated with ``ALTER ROLE palace SET statement_timeout = '30s'``;
  this PR makes the in-code guard actually fire.

  Fix: wrap ``SET LOCAL`` + the ``cypher()`` execute in
  ``with conn.transaction():`` so both share one BEGIN/COMMIT and
  the LOCAL setting scopes the cypher call. Verified empirically
  with psycopg 3.3.4: bare execute pattern takes 0.5s on
  ``pg_sleep(0.5)`` (no timeout); transaction-wrapped pattern fires
  after 0.10s as expected. Regression test pins the source shape so
  future refactors can't quietly un-wrap the block.

  Companion: ``docs/operators/2026-05-26-age-statement-timeout.sql``
  adds a btree expression index on the AGE-native ``a.name``
  access expression. Drops the Entity-side lookup from
  ``Parallel Seq Scan`` (cost 7650 over 472K rows) to
  ``Index Scan`` (cost 32). The existing ``idx_entity_name`` GIN
  index doesn't accelerate the equality predicate AGE generates.

  *Tests:* 1 — test_searcher_stopwords.py::TestGraphExpandCypherSafety::test_statement_timeout_shares_transaction_with_cypher
  *Files:* `mempalace/searcher.py`, `tests/test_searcher_stopwords.py`, `docs/operators/2026-05-26-age-statement-timeout.sql`


## [2026-05-25]


### Added


- **LLM-based KG triple extraction: queue table, async worker, llama.cpp on the palace host** ([`59ac0bc`](https://github.com/techempower-org/mempalace/commit/59ac0bc))
  Two-layer KG architecture: the existing regex extractor produces
  ``MENTIONS`` edges inline on every write; a new LLM-based pipeline
  produces typed ``(Entity)-[:RELATION]->(Entity)`` triples
  asynchronously. The async path decouples extraction latency from
  write latency — session mines no longer block on the LLM.
  Components: a ``mempalace_kg_extraction_queue`` table populated by
  the writethrough hook, an async worker (``mempalace-kg-extract``)
  that claims batches with ``UPDATE ... SKIP LOCKED`` and posts to
  a llama-server endpoint, and a backfill driver
  (``scripts/backfill_kg_triples.py``) for the existing 364K
  drawers. Operator surface: systemd unit at
  ``deploy/systemd/mempalace-kg-extract.service``, environment
  template at ``kg-extract.env.example``, full operator guide at
  ``docs/kg-extraction.md``, and a palace-daemon ``GET
  /kg-extract/status`` endpoint (landed separately in the daemon
  repo). Backfill driver supports 24 in-flight workers per process
  and trivial side-by-side parallelism via the SKIP LOCKED claim.

  *Tests:* test_kg_extractor.py + test_kg_extraction_queue.py + test_kg_triple_worker.py + test_backfill_kg_triples.py
  *Files:* `docs/specs/kg-triple-extraction.md`, `mempalace/kg_llm_extractor.py`, `mempalace/kg_triple_worker.py`, `mempalace/kg_writethrough.py`, `scripts/backfill_kg_triples.py`, `deploy/systemd/mempalace-kg-extract.service`, `deploy/systemd/kg-extract.env.example`, `docs/kg-extraction.md`, `tests/test_kg_extractor.py`, `tests/test_kg_extraction_queue.py`, `tests/test_kg_triple_worker.py`, `tests/test_backfill_kg_triples.py`


## [2026-05-24]


### Added


- **mempalace stats — palace analytics dashboard (#191)** ([`6f994fb`](https://github.com/techempower-org/mempalace/commit/6f994fb))
  ``mempalace stats`` composes ``mempalace_status`` +
  ``mempalace_kg_stats`` + ``mempalace_graph_stats`` (and optionally
  ``mempalace_list_tags``) into a single read-only view of corpus
  health. Renders wings with proportional bars, KG entity/triple
  counts with a relationship-type preview, graph room/tunnel/edge
  counts with the top cross-wing tunnel rooms, and an opt-in
  ``--tags`` breakdown. Standard ``--json`` / ``--quiet`` / ``--top``
  flags. Daemon-only — refuses to run when ``PALACE_DAEMON_URL`` is
  unset rather than surfacing a stale split-brain view from local
  chromadb. Partial daemon failures (e.g. KG offline) inline the
  error in the affected section instead of blanking the dashboard.

  *Tests:* 13 — test_cli_stats.py
  *Files:* `mempalace/cli.py`, `tests/test_cli_stats.py`


### Changed


- **Promote verbatim-vs-derivative essay from research/ to README (#170)** ([`6a264d9`](https://github.com/techempower-org/mempalace/commit/6a264d9))
  The verbatim-vs-derivative axis essay
  (``docs/research/verbatim-vs-derivative-axis.md``) is the
  standalone treatment of Principle 1. Linked inline from the
  README's "What this is" and "Why this fork exists" sections,
  and called out by name in a new "Sources — Synthesis and
  research" subsection alongside the True Memory comparison,
  benchmark survey, and three-patterns research. Also fixes
  two broken anchors in the essay's Further reading section
  (pointed at the old README locations of "the four layers"
  and "the thesis"; both moved to ``docs/ARCHITECTURE.md`` in
  the README pivot) and refreshes the essay's Last-revised
  date. Closes #170.

  *Files:* `README.md`, `docs/research/verbatim-vs-derivative-axis.md`


## [2026-05-23]


### Added


- **CLI wiring: mempalace mine --source <adapter> (#57)** ([`5ed9fa7`](https://github.com/techempower-org/mempalace/commit/5ed9fa7))
  ``mempalace mine --source <name>`` routes through the adapter's
  ``ingest()`` method. Supports ``--source list`` to enumerate
  installed adapters, ``--dry-run`` for preview via
  ``source_summary()``, wing override, and incremental skip checks.
  Handles ``KeyboardInterrupt`` gracefully with partial-progress
  reporting.

  *Tests:* 13 — test_cli_source.py
  *Files:* `mempalace/cli.py`, `tests/test_cli_source.py`


- **Warp terminal source adapter (#62)** ([`2e85585`](https://github.com/techempower-org/mempalace/commit/2e85585))
  ``WarpSourceAdapter`` ingests both command sessions (grouped by
  ``session_id``) and AI queries from Warp's SQLite database at
  ``~/.local/state/warp-terminal/warp.sqlite``. Commands are
  formatted as terminal transcripts with prompt-like prefixes;
  AI queries are formatted as exchange-pair markdown. Graceful
  degradation if ``ai_queries`` table is absent.

  *Tests:* 27 — test_sources_warp.py
  *Files:* `mempalace/sources/warp.py`, `tests/test_sources_warp.py`, `pyproject.toml`


- **OpenCode adapter smoke test against real DB (#56)** ([`a9ed72b`](https://github.com/techempower-org/mempalace/commit/a9ed72b))
  Nine smoke tests validating the OpenCode adapter against the real
  18MB database (35 sessions, 69 drawers). Verifies shape, content
  format, wing derivation, source_file stability, metadata flatness,
  and session uniqueness. Excluded from default CI via ``@slow`` mark.

  *Tests:* 9 — test_opencode_smoke.py (marked @slow)
  *Files:* `tests/test_opencode_smoke.py`


- **Codex, Gemini, and Aider source adapters (#61, #59)** ([`0c23165`](https://github.com/techempower-org/mempalace/commit/0c23165))
  Three new corpus-origin adapters: ``CodexSourceAdapter`` parses
  Codex CLI JSONL (``session_meta`` + ``event_msg``),
  ``GeminiSourceAdapter`` parses Gemini CLI JSONL
  (``session_metadata`` + ``user``/``gemini``), and
  ``AiderSourceAdapter`` parses Aider markdown chat history
  (``# aider chat started at`` headers + ``####`` user turns).
  All registered as entry points.

  *Tests:* 31 — test_sources_codex.py, test_sources_gemini.py, test_sources_aider.py
  *Files:* `mempalace/sources/codex.py`, `mempalace/sources/gemini.py`, `mempalace/sources/aider.py`, `tests/test_sources_codex.py`, `tests/test_sources_gemini.py`, `tests/test_sources_aider.py`, `pyproject.toml`


- **Filesystem + conversation source adapters (#63)** ([`9a1facf`](https://github.com/techempower-org/mempalace/commit/9a1facf))
  Thin adapter wrappers around ``miner.scan_project()`` and
  ``convo_miner.scan_convos()`` implementing the
  ``BaseSourceAdapter`` interface. ``FilesystemSourceAdapter``
  yields ``DrawerRecord`` per chunk with route hints;
  ``ConversationSourceAdapter`` does the same for conversation
  transcript files.

  *Tests:* 25 — test_sources_filesystem.py, test_sources_conversations.py
  *Files:* `mempalace/sources/filesystem.py`, `mempalace/sources/conversations.py`, `tests/test_sources_filesystem.py`, `tests/test_sources_conversations.py`


### Fixed


- **Widen auto-query signal patterns for natural recall phrases** ([`33e780e`](https://github.com/techempower-org/mempalace/commit/33e780e))
  The ``_EXPLICIT_RE`` pattern in ``auto_query/signals.py`` only
  matched ``remind me`` — missed ``remember``, ``do we have``,
  ``what did we``, etc. Added 6 new patterns covering natural
  recall phrases. Also fixed shell pre-filter ordering bug (turn
  counter was computed after the filter that referenced it) and
  bumped hook timeout from 2000ms to 5000ms.

  *Files:* `mempalace/auto_query/signals.py`


### Performance


- **Native rename_wing backend operation + CLI command (#154)** ([`d045f83`](https://github.com/techempower-org/mempalace/commit/d045f83))
  The ``mempalace_rename_wing`` MCP tool was unusably slow on
  postgres — the inherited ``update()`` re-embedded every document
  via ``upsert()``. Fix: ``PostgresCollection.rename_wing()``
  override with single ``UPDATE SET wing = %s WHERE wing = %s``
  (atomic, milliseconds for 20K+ drawers). Also adds
  ``PostgresCollection.update()`` metadata-only fast path,
  simplifies MCP tool from 40-line loop to 3-line delegation,
  and adds ``mempalace rename-wing`` CLI subcommand with daemon
  routing and ``--dry-run`` support.

  *Tests:* 7 — test_backends.py, test_mcp_server.py, test_cli.py
  *Files:* `mempalace/backends/base.py`, `mempalace/backends/postgres.py`, `mempalace/cli.py`, `mempalace/mcp_server.py`


## [2026-05-22]


### Added


- **Standalone essay: the verbatim-vs-derivative axis (#47)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  ``docs/research/verbatim-vs-derivative-axis.md`` — 3300-word
  essay developing the fork's core architectural claim: store
  verbatim, derive lazily, derivatives are replaceable. Covers
  empirical signal (recovery-collection 210x token gap), vendor
  validation (Anthropic Dreams API), competitive analysis
  (Mem0/Letta/Cognee/Hindsight), and five named limits. Closes #47.

  *Files:* `docs/research/verbatim-vs-derivative-axis.md`


- **Research doc: uncertainty-aware retrieval analysis (#84)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  ``docs/research/uncertainty-aware-retrieval.md`` analyses the
  MIT CSAIL paper *Beyond Binary Rewards* (Damani et al.,
  arXiv:2507.16806) for applicability to mempalace's hybrid
  search stack. The headline technique (RLCR) does not transfer
  directly; two transferable kernels proposed: calibrated
  ``confidence`` field via isotonic regression, and Brier-score
  eval column in the harness. Closes #84.

  *Files:* `docs/research/uncertainty-aware-retrieval.md`


- **Design doc: scope/collection filter on mempalace_search (#76)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  ``docs/designs/scope-collection-filter.md`` evaluates the four
  design alternatives raised in
  techempower-org/mempalace#76 for whether ``mempalace_search``
  should expose a cross-collection filter now that the storage
  layer (postgres + pgvector + chroma) supports
  multi-collection-per-palace as a first-class capability:

  1. **Status quo, document.** ``mempalace_search`` stays
     drawers-only. Cheapest; ratifies the post-PR-#8 reality.
  2. **``collections=`` parameter.** Generalises the retired
     ``kind=`` filter; ranks across collections via RRF.
  3. **Per-collection sibling tools** (``mempalace_search_<X>``).
     Most additive; **echoes the recovery-collection failure mode
     where writes shipped before the read tool did.**
  4. **Federated default.** Single tool reads all collections,
     fused via RRF. Highest implementation cost; calibration
     regressions are silent.

  Recommendation: **Option 1 today, Option 2 the day a second
  MCP-visible collection earns its read surface.** PR #8 retired
  ``mempalace_session_recovery``; this fork now exposes exactly
  one MCP-visible collection (``mempalace_drawers``). Resurrecting
  a cross-collection parameter today is a future-need overshoot.
  Option 2's API delta (``collections: list[str] | None = None``,
  default ``["mempalace_drawers"]``) is forward-compatible and
  stays non-breaking when triggered. Option 3 is deferred
  indefinitely — the recovery-collection split is the case study
  for why writes-before-reads goes wrong.

  Includes a trade-offs matrix across complexity, performance,
  UX, backwards compat, and the
  "echoes a known failure mode" axis; impact analysis on
  palace-daemon ``/search``, SME's
  ``MemPalaceDaemonAdapter``, and the MCP tool surface; explicit
  trigger conditions for revisiting Option 1 → Option 2.

  Closes techempower-org/mempalace#76.

  *Files:* `docs/designs/scope-collection-filter.md`


- **Agent-shaped CLI surface — --json / --quiet for non-MCP integration** ([`25ed900`](https://github.com/techempower-org/mempalace/commit/25ed900))
  ``mempalace status``, ``mempalace search`` and ``mempalace mined``
  now accept ``--json`` / ``-j`` and ``--quiet`` / ``-q`` flags
  (both pre- and post-subcommand). With ``--json`` the command
  emits a JSON document on stdout whose shape mirrors the matching
  MCP tool response (``mempalace_search``, ``mempalace_status``),
  so an agent can switch between MCP and CLI without rewriting
  parsers. With ``--quiet`` decorative chrome (banner lines,
  divider rules, the daemon-routing announcement on stderr) is
  suppressed.

  Auto-detect: when stdout is not a TTY, quiet mode is on by
  default so piped output (``mempalace status | jq …``) stays
  clean. Explicit ``--quiet`` / ``--json`` still override the
  detection.

  Exit codes (per techempower-org/mempalace#44):

  - ``0`` success / at least one result
  - ``1`` no results (search returned empty; mined found nothing)
  - ``2`` palace unavailable (daemon unreachable, palace missing,
    ``chroma.sqlite3`` absent)
  - ``64`` bad args (argparse default)

  This is the substrate for non-Claude-Code agents (opencode,
  codex, gemini-cli, aider) that don't have MCP source-adapters
  yet, plus hooks and slash commands that shell out to the CLI
  from any harness without native MCP support. Composes with the
  multi-agent ecosystem integration tracked in #38.

  Tracks techempower-org/mempalace#44.

  *Tests:* 30 tests in tests/test_cli_json.py — TestResolveQuiet (6),
TestEmitJson (3), TestCmdStatusJson (4), TestCmdSearchJson (5),
TestCmdMinedJson (3), TestQuietSuppressesChrome (1),
TestParserAcceptsFlags (8).

  *Files:* `mempalace/cli.py`, `tests/test_cli_json.py`


- **Design eval: multi-palace separation — curated vs auto-mined (#45)** ([`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4))
  ``docs/designs/multi-palace-separation.md`` evaluates two
  architectures for @kostadis's curated-vs-auto-mined separation
  raised in upstream discussion #1018: collection partitioning
  inside one palace versus multiple palaces side-by-side. Answers
  the six design questions in issue #45 (palace_path shape,
  per-hook target, search surface, daemon routing, shared
  embedder, CLI surface) on the collection-partition track first,
  with multi-palace as a deferred promotion if the partition
  layer falls short.

  Carries forward the P8 lesson explicitly — the recovery-collection
  split shipped 2026-04-25 and was retired 2026-05-05 because
  the partition was write-side without read-side parity. The
  design rules every named partition must earn a search surface
  from day one; ``searchable: false`` is opt-out, not the default.

  Coordinates with #76 (scope/collection filter on search) — the
  ``partition`` / ``partitions`` parameter shape proposed here
  is the same surface #76 needs, picking one name avoids drift
  between two parallel designs.

  Design, not implementation. No runtime change. Tracks
  techempower-org/mempalace#45.

  *Files:* `docs/designs/multi-palace-separation.md`


- **Document .sh shim delegation to palace-daemon (counter-position to upstream #1069)** ([`bf0a4d0`](https://github.com/techempower-org/mempalace/commit/bf0a4d0))
  Upstream MemPalace/mempalace#1069 wants the per-event hook
  ``.sh`` wrappers consolidated into shims delegating to
  ``mempalace hook run`` — i.e. all hook logic lives inside the
  ``mempalace`` Python CLI. This fork went the opposite
  direction post-2026-05-11: the shims delegate to
  ``palace-daemon/clients/hook.py`` (a stdlib-only Python
  script in a sibling repo) which speaks HTTP to a single
  FastAPI gateway. ``mempalace`` itself is no longer in the
  hook call path.

  ``docs/fork-decisions/sh-shim-strategy.md`` captures the
  rationale (back-compat with stale Claude Code sessions,
  operational simplicity, graceful absence when palace-daemon
  isn't installed), the delegation diagram, the shim
  template, and the conditions under which we'd re-converge
  with upstream #1069.

  ``scripts/mempalace-search.sh`` is a non-hook sample of the
  same delegation pattern — HTTP GET to ``/search`` against
  the daemon — included as a copy-paste template for
  contributors adding new delegating shims.

  No code or runtime change: this entry documents existing
  shims (``.claude-plugin/hooks/*.sh``,
  ``.codex-plugin/hooks/*.sh``) that have been delegating to
  palace-daemon since the 2026-05-11 split-brain fix.

  Tracks techempower-org/mempalace#69.

  *Files:* `docs/fork-decisions/sh-shim-strategy.md`, `scripts/mempalace-search.sh`


- **Honor ~/.mempalace/RETIRED marker — refuse default palace, surface retire message** ([`798cf14`](https://github.com/techempower-org/mempalace/commit/798cf14))
  Recurring confusion source on this fork: any code path that opens
  mempalace without ``PALACE_DAEMON_URL`` set silently falls
  through to the default chroma palace at ``~/.mempalace/palace``
  and reports a smaller, stale drawer count. Today an opencode
  agent ran the CLI directly and saw 24,920 drawers, then noticed
  the daemon said 310,031 and got confused trying to reconcile —
  the local palace was a retired pre-pgvector-cutover artifact
  with broken HNSW.

  When a user has retired their local palace in favor of a
  daemon-routed setup, they can drop a text file at
  ``~/.mempalace/RETIRED`` explaining the situation. Three layers
  honor it:

  - ``mempalace/mcp_server.py:_check_local_palace_retired`` —
    ``_get_collection_chroma`` calls this at entry. If the marker
    exists AND the configured palace path resolves to the
    default, the open is refused; ``_no_palace`` returns a new
    error type ``palace.local_retired`` with the marker contents
    as the message. ``MEMPALACE_ALLOW_RETIRED_PALACE=1`` is the
    escape hatch for forensic reads of the archived palace.
  - ``mempalace/palace.py:_open_collection_or_explain`` — the
    four CLI-facing "No palace found" emit sites route through a
    new inner ``_emit_palace_missing()`` helper that checks the
    marker first.
  - ``mempalace/cli.py:_print_retired_local_palace_or_default`` —
    four ``cmd_*`` paths that printed
    ``"No palace found at ... Run: mempalace init <dir>"``
    directly now route through the helper.

  Tests: ``tests/test_local_palace_retired.py`` (4 cases —
  default+marker triggers retired text; no-marker falls through
  to init hint; explicit ``--palace`` ignored; escape-hatch env
  var bypasses).

  *Files:* `mempalace/mcp_server.py`, `mempalace/palace.py`, `mempalace/cli.py`, `tests/test_local_palace_retired.py`


### Fixed


- **Empty repo .opencode/opencode.json mcp block — disabled flag wasn't being respected** ([`7133eee`](https://github.com/techempower-org/mempalace/commit/7133eee))
  ``.opencode/opencode.json`` from upstream PR #1567 spawns a
  local ``mempalace.mcp_server`` when opencode launches in the
  repo root. On daemon-routed setups this creates **two MCP
  servers exposing different palaces** — the user-level wrapper
  hitting the daemon, and the repo-level spawn hitting the
  local store. PR #108 attempted ``enabled: false`` but opencode
  merges entries by name across configs and the repo
  ``command`` overrode the user-level one anyway.

  This PR strips the ``mcp`` block from the repo config
  entirely. User-level wrapper becomes the sole source of truth.
  Contributors who don't have a daemon set up can add their own
  user-level config or a ``.opencode/opencode.local.json``
  (gitignored).

  *Files:* `.opencode/opencode.json`


- **Drop \$comment from .opencode/opencode.json — schema rejects unknown root keys** ([`637bb01`](https://github.com/techempower-org/mempalace/commit/637bb01))
  Commit ``47018e5`` (PR #108) added a ``\$comment`` field to
  ``.opencode/opencode.json`` explaining why the repo-level MCP
  entry defaulted to ``enabled: false``. Opencode's strict
  schema validator rejected the unknown root key with
  ``ConfigInvalidError`` and refused to start the TUI:

      Error: 4 of 5 requests failed: Unexpected server error.
      Affected startup requests: config.providers, provider.list,
      app.agents, config.get

  JSON parses (``\$comment`` is a popular convention,
  JSON-Schema recognizes it), but opencode doesn't allow it.
  Removing the field unblocks startup; explanations move to
  commit messages + PR descriptions.

  *Files:* `.opencode/opencode.json`


- **Disable repo-level MCP entry by default + venv-python fallback** ([`47018e5`](https://github.com/techempower-org/mempalace/commit/47018e5))
  First attempt at the daemon-routed-vs-local-spawn double-server
  problem from upstream PR #1567's ``.opencode/opencode.json``.
  Set ``enabled: false`` on the repo entry; switched the spawn
  command from bare ``python -m mempalace.mcp_server`` to
  ``.venv/bin/python -m mempalace.mcp_server`` so a contributor
  flipping ``enabled`` back to true would actually find mempalace
  installed (uv-managed clones have it in the venv, not on PATH).

  Superseded same-day by ``opencode-repo-config-empty-mcp``
  (#110) — opencode's config merger doesn't actually honor
  ``enabled: false`` for command overrides, so the entry had to
  be stripped entirely.

  *Files:* `.opencode/opencode.json`


## [2026-05-21]


### Added


- **Bundled OpenCode live-capture plugin that bypasses option-K v1.2.1 bugs (filed upstream as #4, #5)** ([`5522623`](https://github.com/techempower-org/mempalace/commit/5522623))
  Adds `examples/opencode/live-capture/` — a self-contained
  OpenCode plugin (JS) + Python helper that POSTs verbatim
  session transcripts to the daemon's `/silent-save` endpoint on
  every `session.idle`.

  Background: while documenting the integration recipe
  (`opencode-integration-recipe` below), end-to-end testing
  revealed that the upstream option-K
  [`opencode-plugin-mempalace`](https://www.npmjs.com/package/opencode-plugin-mempalace)
  v1.2.1 cannot actually push drawers in a daemon-routed setup —
  two compounding bugs, both filed upstream:

  - [option-K#4](https://github.com/option-K/opencode-plugin-mempalace/issues/4):
    The plugin subscribes to `chat.message`, which OpenCode never
    publishes. The message counter never increments, `session.idle`
    sees `hasPendingMessages() === false`, and **the plugin never
    mines a drawer**. Verified by inspecting bus types in
    `~/.local/share/opencode/log/*.log` against the canonical event
    taxonomy at [opencode.ai/docs/plugins](https://opencode.ai/docs/plugins).
  - [option-K#5](https://github.com/option-K/opencode-plugin-mempalace/issues/5):
    Even with #4 patched, `mineSync` calls `mempalace mine <dir>`,
    which the *remote* daemon evaluates against ITS OWN filesystem.
    For multi-host setups (palace-daemon on a different machine
    from OpenCode), the daemon returns 400 because the local
    path doesn't exist on its filesystem.

  The bundled plugin sidesteps both by:

  1. Subscribing to `session.idle` / `session.deleted` /
     `session.status[idle]` directly (no message counter).
  2. Reading OpenCode's local SQLite session DB client-side.
  3. POSTing the extracted transcript to the daemon's
     `/silent-save` endpoint (the same endpoint MemPalace's
     Claude Code stop hook uses).

  The Python helper imports `_extract_session_messages` and
  `_session_transcript` from `mempalace/sources/opencode.py` so
  the transcript shape matches `OpenCodeSourceAdapter` exactly.

  Also splits the previously combined option-K patch into two
  independently-applicable files:

  - `examples/opencode/option-k-plugin-daemon-routing.patch` —
    Fix 1 (option-K#1, `isInitialized()` daemon detection).
  - `examples/opencode/option-k-plugin-message-updated.patch` —
    Fix 2 (option-K#4, `chat.message` → `message.updated`).

  `docs/integrations/opencode.md` now documents both deployment
  options (bundled plugin for remote-daemon, option-K plugin +
  patches for local palaces).

  *Files:* `examples/opencode/live-capture/mempalace-live-capture.js`, `examples/opencode/live-capture/capture-session.py`, `examples/opencode/option-k-plugin-daemon-routing.patch`, `examples/opencode/option-k-plugin-message-updated.patch`, `docs/integrations/opencode.md`


- **Documented OpenCode integration recipe (read-side MCP + push plugin + retrospective adapter)** ([`60dc9e6`](https://github.com/techempower-org/mempalace/commit/60dc9e6))
  Adds `docs/integrations/opencode.md` and an `examples/opencode/`
  directory capturing the three-direction OpenCode + MemPalace
  integration recipe for daemon-routed setups:

  - **Read** — `~/.config/opencode/opencode.jsonc` MCP entry pointing
    at `palace-daemon/clients/mempalace-mcp-wrapper.sh` (sources
    `~/.config/palace-daemon/env` so the API key never lands in
    plaintext config).
  - **Push (live)** — option-K's `opencode-plugin-mempalace` npm
    package (project-basename wings, default 15-message threshold,
    session.idle flush, SIGINT/SIGTERM rescue, pre-compaction
    injection — closest match to MemPalace's Claude Code stop-hook
    pattern).
  - **Pull (retrospective)** — the cherry-picked
    `OpenCodeSourceAdapter` from upstream PR #1484, run via
    `mempalace mine --source opencode` for one-shot backfill of
    historical sessions.

  Includes a re-applicable patch
  (`examples/opencode/option-k-plugin-daemon-routing.patch`) for
  option-K's plugin v1.2.1 issue #1, where `isInitialized()` passes
  `--palace <local-dir>/.mempalace/palace` to `mempalace status`,
  forcing a local-store lookup that bypasses `PALACE_DAEMON_URL`
  routing. Without the patch the plugin re-runs `mempalace init
  --yes <dir>` on every OpenCode start (idempotent against the
  daemon, just wasteful); with the patch init+isInitialized
  short-circuit when daemon-routed mode is detected.

  Why the recipe lives here rather than upstream: this fork's
  single-writer-via-palace-daemon shape doesn't match upstream's
  assumed local-CLI install pattern (Milofax #297, geco #1524, and
  Dxrk #1567 all assume a local mempalace install). Upstream PRs
  will eventually subsume parts of this — when they do, the YAML
  entries become removable; for now the recipe captures what
  actually works on a daemon-routed box.

  *Files:* `docs/integrations/opencode.md`, `examples/opencode/opencode.jsonc.example`, `examples/opencode/option-k-plugin-daemon-routing.patch`


- **.opencode/opencode.json — repo-root MCP config so opencode picks up mempalace automatically** ([`ba16b82`](https://github.com/techempower-org/mempalace/commit/ba16b82))
  Cherry-pick of upstream PR #1567 (Dxrk777). Adds
  `.opencode/opencode.json` so that running `opencode` in the
  mempalace repo root automatically wires `mempalace` as a local
  MCP server — useful for contributors who use OpenCode for
  development on the project itself.

  Two-commit cherry-pick:

  - `013ac63` — initial config with `command: ["mempalace-mcp"]`
  - `ba16b82` — gemini-code-assist review feedback: switch to
    `command: ["python", "-m", "mempalace.mcp_server"]` for
    portability across install methods (pip vs uv vs dev install)

  This is the **dev/contributor surface** — it lives in the repo
  and only matters when running OpenCode against the repo root.
  Per-user setups should use `~/.config/opencode/opencode.jsonc`
  with the daemon-aware wrapper (see `docs/integrations/opencode.md`).

  *Upstream:* [PR #1567](https://github.com/MemPalace/mempalace/pull/1567) (CLOSED)
  *Files:* `.opencode/opencode.json`


- **OpenCodeSourceAdapter (RFC 002) — retrospective ingest of OpenCode SQLite sessions** ([`2ffe652`](https://github.com/techempower-org/mempalace/commit/2ffe652))
  Cherry-pick of upstream PR #1484. Adds
  `mempalace/sources/opencode.py` — an RFC 002 `BaseSourceAdapter`
  that ingests OpenCode AI-coding-CLI session transcripts from
  `~/.local/share/opencode/opencode.db` into the palace, formatted
  to match `convo_miner`'s exchange-pair drawer shape.

  Five-commit cherry-pick:

  - `2c368c6` — initial adapter (482-line `opencode.py`, 6
    opencode-namespaced reference transformations in
    `transforms.py`, entry-point registration, 28 tests, sample
    SQLite-schema-verbatim fixture)
  - `3ff7043` — gemini-code-assist review fixes: missing
    `opencode_session_version` in metadata (broke incremental
    `is_current`), `_skip_requested` private access, `filed_at`
    hoisted out of chunk loop, PEP 8 import position
  - `9531532` — igorls review fixes: ruff F401/E402 in tests,
    route-hint wing/drawer-stage precedence mismatch (RFC 002 §2.5),
    unjustified `# noqa` cleanup
  - `18ab021` + `2ffe652` — CI ruff 0.4.x format passes

  Adapter conformance via RFC 002 §7.3 declared-transformation
  round-trip; one drawer per exchange-pair; `source_file` shape
  `opencode://<absolute-db-path>#session=<sid>`; wing routes from
  `session.directory` basename (matching the live-capture plugin's
  taxonomy); incremental ingest works via `opencode_session_version`.

  Originated from JakobSachs's spadework on upstream PR #23 (DB
  schema reverse engineering, session/message/part traversal,
  tool-input/tool-output stripping). PR #23 is still OPEN but
  CONFLICTING and unresponsive since 2026-04-08; #1484 carries
  `Co-authored-by: JakobSachs` per coordination on #23.

  *Tests:* 28 OpenCode adapter tests pass; full suite 2133 passed / 33 skipped (zero regressions on fork main + 60-commit upstream sync baseline)
  *Upstream:* [PR #1484](https://github.com/MemPalace/mempalace/pull/1484) (OPEN)
  *Files:* `mempalace/sources/opencode.py`, `mempalace/sources/transforms.py`, `mempalace/sources/context.py`, `pyproject.toml`, `tests/test_sources_opencode.py`, `tests/fixtures/opencode/sample_session_2026_05_12/README.md`, `tests/fixtures/opencode/sample_session_2026_05_12/build_fixture.py`, `tests/test_corpus_origin_integration.py`


- **Pending-writes journal + replay so daemon outages stop being silent** ([`0c34464`](https://github.com/techempower-org/mempalace/commit/0c34464))
  Closes a silent-data-loss gap exposed by the 2026-05-17 power
  event: when ``PALACE_DAEMON_URL`` is set and the daemon's
  backend is unreachable, the hook write path (``_post_daemon_mine``)
  logged the failure and dropped the request — no local fallback,
  no retry, no user-visible signal. Hooks fell silent for ~3 days
  before noticed.

  New ``mempalace/pending_queue.py`` appends each dropped request
  to ``~/.mempalace/pending/YYYY-MM-DD.jsonl`` (fsynced, atomic).
  ``mempalace replay`` and the session-start hook drain the queue
  by re-issuing requests to the daemon once it recovers, with
  ``(dir, wing, mode)`` dedup so a long outage doesn't replay the
  same target dozens of times.

  Session-start hook also emits a one-line ``systemMessage``
  warning when the daemon ``/health`` is non-OK or the queue has
  pending entries — throttled to once per ``session_id``.

  *Tests:* tests/test_pending_queue.py (16 tests: enqueue, count, replay,
dedup, atomic rewrite, CLI integration, partial-failure exit code).
tests/test_hooks_cli.py: added 3 session-start cases + extended
``test_post_daemon_mine_returns_false_on_error`` to assert the
enqueue side effect.

  *Files:* `mempalace/pending_queue.py`, `mempalace/hooks_cli.py`, `mempalace/cli.py`, `tests/test_pending_queue.py`, `tests/test_hooks_cli.py`


### Fixed


- **Stub resources/list + prompts/list so MCP clients stop ERROR-logging on connect** ([`6ca0670`](https://github.com/techempower-org/mempalace/commit/6ca0670))
  OpenCode 1.15.x and other MCP clients probe ``resources/list``
  and ``prompts/list`` on connect to discover server
  capabilities. mempalace's MCP server only exposes ``tools/*``;
  these probes returned ``-32601: Unknown method``, which
  clients log as ERROR every session. Two log-noise lines per
  session, surfacing as scary text in opencode's TUI.

  Both methods are optional per the MCP spec. Return empty
  lists instead of the error, matching what other MCP servers
  without resources/prompts do (e.g. server-everything, the
  filesystem reference server).

  *Tests:* tests/test_mcp_server.py — two new TestProtocol cases asserting
empty-list shape and absence of ERROR.

  *Files:* `mempalace/mcp_server.py`, `tests/test_mcp_server.py`


- **MCP server distinguishes 'backend unreachable' from 'no palace found'** ([`0c34464`](https://github.com/techempower-org/mempalace/commit/0c34464))
  The CLI's misleading ``Run: mempalace init <dir>`` hint was
  the diagnostic blocker during the 2026-05-17 outage: the daemon
  was up, postgres was down, and every search returned "No palace
  found" — pointing JP at a re-init that wasn't the problem.

  ``mempalace/mcp_server.py:_get_collection_postgres`` now records
  the last connection error in a module-level slot, and
  ``_no_palace()`` reads it to return one of three responses:

    * ``palace.backend_unreachable`` — for psycopg2 OperationalError
      (the actual power-event failure), with hint
      ``Check: docker ps mempalace-db``.
    * ``palace.backend_error`` — for any other backend exception,
      with hint to check ``journalctl -u palace-daemon``.
    * ``"No palace found"`` — only when there's no recent error
      (the legitimate uninitialised case).

  Backend cache is also dropped on failure so the daemon's pool
  reconnects cleanly when postgres comes back, without needing a
  daemon restart.

  *Tests:* tests/test_mcp_server_backend_unreachable.py (5 tests: default,
OperationalError mapping, generic error mapping, error capture
on failure, error cleared on successful reopen).

  *Files:* `mempalace/mcp_server.py`, `mempalace/cli.py`, `tests/test_mcp_server_backend_unreachable.py`


## [2026-05-17]


### Added


- **mempalace_walk_palace MCP tool — agent walks the palace via AGE Cypher** ([`8022ecb`](https://github.com/techempower-org/mempalace/commit/8022ecb))
  Phase 6 of the AGE-integration plan. Exposes the "agent walks into
  the palace finding wings, rooms, drawers" metaphor as a single MCP
  tool over the unified palace+entity graph (Wing → Room → Drawer →
  MENTIONS → Entity) built across Phases 1-4 in this branch.

  Three traversal modes via mutually-exclusive anchors:
  - `start_wing="memorypalace"` — walks down the hierarchy: rooms
    (d=1), drawers (d=2), entities (d=3)
  - `start_room="problems"` — drawers across all wings (d=1), then
    entities (d=2)
  - `start_entity="pgvector"` — inverse walk: drawers mentioning it
    (d=1), then the rooms+wings containing them (d=2)

  Result envelope: `{start, depth, walk: [{wing, room, drawer, entity}],
  stats: {wings_touched, rooms_touched, drawers_touched, entities_touched}}`.

  Smoke-tested on `sme_lme_bench`: `walk_palace(start_entity='pgvector',
  depth=2)` returns the 3 drawers mentioning it plus their containing
  rooms+wings; `walk_palace(start_room='postgres', depth=2)` returns
  the postgres.py drawer plus its 3 mentioned entities.

  Requires `MEMPALACE_BACKEND=postgres` and AGE graph populated via
  `kg_writethrough` (Phase 2) or `backfill_age` (Phase 4).

  *Files:* `mempalace/mcp_server.py`


- **Backfill AGE graph from existing drawer table — restartable, checkpointed** ([`b3f0206`](https://github.com/techempower-org/mempalace/commit/b3f0206))
  Phase 4 of the AGE-integration plan. New module
  `mempalace/backfill_age.py` with CLI entry point that reads the
  drawer table once and builds the full Wing/Room/Drawer/MENTIONS
  graph in AGE. Companion to `migrate_to_postgres` — that script
  copies chroma → postgres, this one copies postgres-drawers →
  postgres-AGE.

  Design:
  - Restartable via `mempalace_kg_backfill_state` checkpoint table
    (phase, key) — re-running skips already-processed (wing, room)
    or drawer keys.
  - Idempotent via MERGE on identity columns; safe to re-run.
  - Bounded memory via named server-side cursor — never loads the
    full drawer table into memory.
  - Configurable scope: `--wing memorypalace` for one wing,
    `--skip-palace` to add only entity edges to existing structure,
    `--skip-entities` for fast "high-level palace map" first pass.

  Companion `add_mention(drawer_id, entity_name)` method on
  `KnowledgeGraphAGE` for the (Drawer)-[:MENTIONS]->(Entity) edge
  pattern. CREATE-ALWAYS edge semantics (no upsert) — matches the
  SQLite KG triples-table behavior. AGE 1.6.0 doesn't support `SET`
  on edge properties or `coalesce` in SET, so callers that want
  idempotency track state externally (backfill checkpoint table
  does this).

  Tested on `sme_lme_bench` (1181 docs wing chunks → 6015 entities
  + 13721 MENTIONS edges in 5.85 min). Production palace projection:
  ~22 hours for 274K drawers — overnight job.

  *Files:* `mempalace/backfill_age.py`, `mempalace/knowledge_graph_age.py`


- **Wing/Room/Drawer hierarchy as native AGE nodes; Cypher MATCH walks palace structure** ([`ff583c0`](https://github.com/techempower-org/mempalace/commit/ff583c0))
  Phase 3 of the AGE-integration plan. Mirrors `mempalace.palace_graph`'s
  SQL-aggregation pattern into AGE so Cypher MATCH walks the palace
  structure natively — no SQL aggregation per query.

  New module `mempalace/palace_graph_age.py`:
  - `populate_from_postgres(kg, dsn, table_name, skip_drawers,
    skip_tunnels)` — reads drawer table, builds
    Wing/Room/Drawer/SHARED_VIA in AGE. Idempotent via MERGE.
    Three-pass design so `skip_drawers` gives a fast high-level
    palace map without per-drawer cost on huge palaces.
  - `walk_wing(kg, wing, depth)` — structured walk primitive
    returning `[{wing, room, drawer, entity}]` rows.
  - `list_wings`, `list_rooms_in_wing`, `list_drawers_in_room`,
    `tunnels_from_wing` — read-side helpers ready for MCP-tool
    wiring (Phase 6).

  Schema:
  ```
  Wing  -[:CONTAINS]->  Room  -[:CONTAINS]->  Drawer  -[:MENTIONS]->  Entity
  Wing  -[:SHARED_VIA {via_room}]-  Wing      (tunnels)
  ```

  The MENTIONS edges connect structural location (Phase 3) to the
  kg_writethrough layer (Phase 2) into one unified graph an agent
  can navigate. AGE Cypher dialect respected: no edge-type union
  `[:A|B]` (AGE 1.6.0 errors), so `walk_wing(depth=3)` uses
  `[:RELATION]` with a property filter instead.

  Smoke-tested on `sme_lme_bench`: 5344 chunks across 2 wings
  (code/docs) → 237 rooms, 238 CONTAINS edges, 1 SHARED_VIA tunnel
  via the `cli` room (appears in both wings).

  *Files:* `mempalace/palace_graph_age.py`


- **Write-through middleware on PostgresCollection — entities populate AGE on every drawer write** ([`3321d83`](https://github.com/techempower-org/mempalace/commit/3321d83))
  Phase 2 of the AGE-integration plan. Adds a write-through hook on
  `PostgresCollection.add`/`upsert` that extracts entities from the
  document and creates `(Drawer)-[:MENTIONS]->(Entity)` edges in
  AGE. Means the KG is populated as the palace is filled, not as a
  separate offline pass.

  Plumbing:
  - `PostgresCollection._insert_rows` — after the row commits, calls
    `self._kg_writethrough(drawer_id, document, metadata)` if
    registered. Hook errors caught + logged, never raised — KG
    enrichment is opportunistic, never blocks writes.
  - `PostgresCollection.set_kg_writethrough(hook)` — registration
    API. Default (no hook) is zero overhead — vector-only behavior
    byte-identical to pre-Phase-2.

  New module `mempalace/kg_writethrough.py`:
  - `make_age_writethrough(kg, extractor)` — canonical hook factory.
    Caps at `max_entities_per_drawer` (default 100) so per-drawer
    write latency stays bounded.
  - `make_null_writethrough()` — no-op for tests / disabling.
  - `make_writethrough_from_env()` — env-var-driven config:
    `MEMPALACE_KG_WRITETHROUGH=1` + `MEMPALACE_KG_EXTRACTOR=regex|null`.
  - `_builtin_regex_extractor` — fallback when SME's extractor isn't
    importable. Captures capitalized proper nouns, hyphenated
    identifiers, version strings.

  Extractor is pluggable: any callable matching `(text) -> list[Entity]`
  where Entity has `.name` works. Tested with SME's two-pass regex
  extractor; spaCy and LLM extractors are next on the swap-in list.

  Smoke test: fresh AGE graph + `coll.upsert(2 drawers about
  Atakan/FT-300/AGE/mempalace-Phase-2)` → 10 entities, 8 MENTIONS
  edges, all current.

  *Files:* `mempalace/backends/postgres.py`, `mempalace/kg_writethrough.py`


- **KnowledgeGraphAGE API parity with SQLite KG: add_entity, invalidate, query_entity, query_relationship, timeline, seed_from_entity_facts** ([`ff7187d`](https://github.com/techempower-org/mempalace/commit/ff7187d))
  Phase 1 of the AGE-integration plan. Brings `KnowledgeGraphAGE` to
  API parity with `mempalace.knowledge_graph.KnowledgeGraph` (the
  SQLite backend). Previously only `add_triple`, `query_triples`,
  `stats`, `clear` were implemented; the 5 missing methods make AGE
  a drop-in replacement for SQLite without requiring callsite
  changes.

  Methods added (all mirror SQLite semantics):
  - `add_entity(name, entity_type, properties)` — MERGE pattern;
    last-write-wins on type/properties since AGE 1.6.0 has no `ON
    CREATE SET`.
  - `invalidate(subject, predicate, object_, ended)` — SET valid_to
    on every active matching triple; inverted-interval guard reads
    existing valid_from first and rejects if ended < valid_from.
  - `query_entity(name, as_of, direction)` —
    outgoing/incoming/both direction filter + as_of temporal filter.
  - `query_relationship(predicate, as_of)` — filter triples by
    relation_type, optional temporal filter.
  - `timeline(entity_name, limit)` — chronological ORDER BY with
    default limit 100.
  - `seed_from_entity_facts(entity_facts)` — bulk-load from
    ENTITY_FACTS dict shape used by `fact_checker.py`.
  - `_entity_id(name)` — id derivation helper matching SQLite KG.

  AGE Cypher dialect gaps documented + worked around:
  - No `ON CREATE SET` → unconditional `SET` on MERGE.
  - No multi-column `RETURN` with AS aliases inside dollar-quoted
    `cypher()` — wired the existing `_run_cypher` alias-parsing path
    to handle all 6 methods cleanly.
  - No list literals (`RETURN [a, b]`) — workaround not needed for
    these methods, but documented for downstream callers.

  Smoke-tested end-to-end: 3 triples (`Atakan -[works_on]-> adaptmem`,
  `Atakan -[works_on]-> mempalace-PRs`, `FT-300 -[trained_by]->
  Atakan`); query_entity outgoing → 2 results; query_entity incoming
  → 1; invalidate(`mempalace-PRs`) → 1 affected, re-query shows
  `valid_to=2026-05-17, current=False`; timeline returns 3 rows
  ordered by valid_from; stats: entities=4, triples=3,
  current_facts=2, expired_facts=1.

  *Files:* `mempalace/knowledge_graph_age.py`


## [2026-05-11]


### Added


- **KnowledgeGraphAGE skeleton — Apache AGE graph bootstrap over psycopg2** ([`a3ee623`](https://github.com/techempower-org/mempalace/commit/a3ee623))
  First commit toward the Apache AGE-backed knowledge graph layer
  that the migration plan calls for. Skeleton class
  `KnowledgeGraphAGE` in `mempalace/knowledge_graph_age.py` opens a
  Postgres connection, loads the AGE extension, sets
  `search_path = ag_catalog, "$user", public` for the session, and
  creates a graph named `mempalace_kg` in `ag_catalog.ag_graph` if
  absent. Idempotent bootstrap; safe to instantiate repeatedly.

  Composes with the pgvector substrate already on main: same
  `apache/age:release_PG16_1.6.0` + `postgresql-16-pgvector`
  derived image; same `mempalace-db` container on disks; same
  psycopg2-binary dependency from the `[postgres]` extra. No new
  driver surface — keeps the dep tree clean.

  Selectable via `MEMPALACE_KG_BACKEND=age` once the
  config-routing layer lands in a follow-up commit; until then,
  `mempalace.knowledge_graph.KnowledgeGraph` (SQLite) stays the
  default and only path. The AGE class mirrors the SQLite KG's
  public interface (constructor + close + context manager) so
  callers can eventually swap backends without code changes.

  Three pytest.skipif-gated tests in
  `tests/test_knowledge_graph_age.py`:
  - `test_age_kg_instantiates` — class constructs cleanly,
    closes without exception.
  - `test_age_graph_created` — `mempalace_kg` is registered in
    `ag_catalog.ag_graph` with a non-null `graphid` after init.
  - `test_age_context_manager` — `with KnowledgeGraphAGE(...) as
    kg:` pattern closes the connection on exit (verifies
    `_conn.closed` is True after).

  Implementation notes:
  - `autocommit=False` matches the SQLite KG's transaction
    semantics so the eventual unified write API can swap
    underneath without semantic surprise. The bootstrap commits
    its own changes; subsequent write operations will control
    their own transactions.
  - Both `LOAD 'age'` and the `SET search_path` are
    session-scoped — any future method taking a fresh cursor on
    this connection must re-run them before issuing Cypher.

  Future commits in this layer: `add_triple()` via Cypher
  MERGE/CREATE, query operations, temporal filtering (`as_of`
  queries), and the `MempalaceConfig.kg_backend` routing flag.

  *Tests:* 1854 passed, 1 skipped, 106 deselected (with `TEST_POSTGRES_DSN`
set against the homelab mempalace-db at <db-host>:5433).
+3 vs the post-sync 1851 baseline; zero regressions.

  *Files:* `mempalace/knowledge_graph_age.py`, `tests/test_knowledge_graph_age.py`


- **CI: gate postgres-backend tests against a pgvector service container** ([`da0bdbb`](https://github.com/techempower-org/mempalace/commit/da0bdbb))
  Adds a `test-postgres` job to `.github/workflows/ci.yml` that
  runs in parallel with the existing `test-linux` / `test-windows`
  / `test-macos` / `lint` matrix. Service container is the public
  `pgvector/pgvector:pg16` image with health checks; a pre-test
  Python step installs the `vector` extension via psycopg2 (no
  `psql` install on the runner needed).

  Test scope is `tests/test_backends_postgres.py` only — three
  `pytest.skipif`-gated tests for backend registration, drawer
  round-trip, and L2 vector distance ordering. The full pytest
  suite is already exercised by `test-linux` without the postgres
  extra; running it again with `TEST_POSTGRES_DSN` set would
  double the suite time on every PR for the marginal coverage of
  three additional tests. The targeted job gives the regression
  signal we want — postgres backend works end-to-end against a
  real database — without that cost.

  AGE is deliberately not in the CI image. The `apache/age` +
  pgvector combined image we deploy on the homelab `mempalace-db`
  isn't needed in CI yet — no test in the repo exercises
  AGE-specific behavior. When knowledge-graph layer tests land,
  the CI image swap (push our derived image to ghcr, or build
  inline) is a separate concern.

  Job timing on first run: 52 seconds total including service
  container startup, pip install of `.[dev,postgres]`, extension
  create, and the 3 smoke tests.

  *Files:* `.github/workflows/ci.yml`


- **PostgreSQL backend via #665 cherry-pick + fork-side adaptations + smoke tests** ([`5e90c72`](https://github.com/techempower-org/mempalace/commit/5e90c72))
  Cherry-pick of skuznetsov's upstream PR
  [#665](https://github.com/MemPalace/mempalace/pull/665) — adds a
  PostgreSQL backend built on the merged #995 / RFC 001
  `BaseBackend` contract. Supports `pg_sorted_heap` when the
  extension is installed; falls back to `pgvector` (the path this
  fork actually runs). INSERT … SELECT FROM unnest() + ON CONFLICT
  for batch writes; lazy vector index creation after a row-count
  threshold; first-class `wing` / `room` columns with btree
  indexes; metadata as `jsonb` with `$eq` / `$ne` / `$in` / `$nin`
  / `$and` / `$or` filter translation. Optional install via
  `pip install -e ".[postgres]"` — only adds `psycopg2-binary`,
  no new ML dependency stack.

  Composition stance is WAIT-for-#665 to merge upstream rather
  than fork-port. Full rationale at
  `docs/internal/pgvector-665-decision.md` (commit `fbd8dbd`):
  conflict surface is moderate (~51 LOC across `palace.py` +
  `tests/test_backends.py` + trivial README/uv.lock); #665 is
  comprehensive and architecturally aligned; the `pg_sorted_heap`
  codepath is gated by extension availability so our deployment
  runs the pgvector fallback cleanly. Documented Plan-B trigger:
  switch to fork-port path if no #665 maintainer activity past
  2026-06-08.

  Four fork-side adaptations rode along with the cherry-pick:

  - **`palace.py` compat shim** (`5e90c72`). `_DEFAULT_BACKEND`
    re-aliased to `get_backend("chroma")` so existing
    `mcp_server.py` cache-clearing on `._clients` / `._freshness`
    and the `palace.close_palace` call site keep working without
    callers migrating to the new abstraction. Migration of those
    five call sites is a follow-up commit; the shim is
    transitional, not permanent.

  - **`palace.get_collection()` accepts None for collection_name**
    (`5c7f234`). Upstream #665 tightened the contract from
    `Optional[str] = None` to `str = DEFAULT_COLLECTION_NAME` and
    resolved the default only when the literal sentinel was
    passed. Fork-side callers
    (`searcher.search_memories`, `convo_miner`, `sweeper`,
    `diary_ingest`, etc.) pass `collection_name=None` per the
    pre-#665 fork convention; the tight contract propagated None
    to chromadb and produced 30 test_searcher failures. Accepting
    both forms (None and `DEFAULT_COLLECTION_NAME`) restores the
    green floor without disturbing #665's structure.

  - **`test_palace_get_collection_uses_configured_collection_name`
    signature update** (`941342b`). `fake_get_collection` now
    accepts `palace=PalaceRef` and `options=` kwargs;
    monkeypatches via `MEMPALACE_COLLECTION_NAME` env var rather
    than the legacy `get_configured_collection_name` function
    (which is now a thin back-compat wrapper around
    `MempalaceConfig().collection_name`).

  - **Smoke tests** (`04c6294`). Three `pytest.skipif`-gated
    integration tests in `tests/test_backends_postgres.py` —
    backend registration as singleton, drawer add/get round-trip,
    L2 distance ordering. Documented in
    `docs/internal/pgvector-665-decision.md` as the contract
    proxy for "the backend is end-to-end working." Activated by
    setting `TEST_POSTGRES_DSN`; skipped by default so machines
    without postgres still see a green floor.

  Substrate stood up on the homelab: `mempalace-db` container at
  `<db-host>:5433` (LAN-bound, internal-only) running PG16 +
  pgvector 0.8.2 + AGE 1.6.0 via `apache/age:release_PG16_1.6.0` +
  apt-installed `postgresql-16-pgvector`. Password in Vaultwarden
  as `mempalace-db-postgres`. Init via `init.sql` mounted at
  `/docker-entrypoint-initdb.d/`. Build context at
  `/opt/mediaserver/mempalace-db/`.

  *Tests:* 1851 passed, 1 skipped, 106 deselected (with `TEST_POSTGRES_DSN`
set). +23 vs the pre-cherry-pick 1828 baseline — 20 from #665's
new postgres backend tests, 3 from the new smoke file. Zero
regressions in non-postgres paths.

  *Upstream:* [PR #665](https://github.com/MemPalace/mempalace/pull/665) (OPEN)
  *Files:* `mempalace/backends/postgres.py`, `mempalace/backends/__init__.py`, `mempalace/backends/registry.py`, `mempalace/palace.py`, `mempalace/config.py`, `pyproject.toml`, `tests/test_backends.py`, `tests/test_backends_postgres.py`, `tests/test_config_extra.py`, `docs/internal/pgvector-665-decision.md`, `docs/postgres_backend.md`, `scripts/install_pg_backend.sh`


### Changed


- **README pivots to the four-layer model + Auto Dream as vindication of the verbatim-vs-derivative axis** ([`55b36ca`](https://github.com/techempower-org/mempalace/commit/55b36ca))
  Substantial README rewrite (+137/-100) reflecting three things
  that landed between the previous refresh (`a67be3f`, the
  2026-05-10 develop sync) and now:

  - **Four-layer model promoted to the lede.** Storage / encoder /
    retrieval / consumption as independently improvable surfaces;
    the empirical claim that model size doesn't fix invocation
    discipline (RLM-Qwen-7B and RLM-Llama-70B both ceiling at
    46.67% recall while Familiar's deterministic pipeline hits
    78.33% on the same jp-realm-v0.1 corpus). Calibration paragraph
    hedges the absolute numbers; methodology disclosure lives in
    `docs/research/`. The earlier "recovery-collection migration"
    lede moves down to "What this fork has learned."

  - **Auto Dream framed as vindication.** Anthropic shipped Auto
    Dream in two research-preview surfaces in late April: a
    consolidator inside Claude Code (manual `/dream` or auto-trigger
    at 24h + 5 sessions; mutates `~/.claude/projects/<project>/memory/`
    in place) and a Managed Agents Dreams API (REST, beta header
    `dreaming-2026-04-21`, models `claude-opus-4-7` and
    `claude-sonnet-4-6`, up to 100 sessions, non-destructive output
    store). The Dreams API design ratifies the verbatim-input /
    derivative-output axis. Replaces the prior "neither has
    consolidation" framing (which was wrong post-2026-04-21) with
    an affirmative claim: the verbatim layer doesn't need
    consolidation; it needs durability.

  - **Substrate section moves from "exploring" to "in flight."**
    Names the live `mempalace-db` test container on the homelab
    LAN, the cherry-pick on `feat/pgvector-age-impl`, and the
    documented Plan-B trigger date (2026-06-08).

  New section: "Convergence with peer systems" triangulates across
  Familiar (deterministic pipeline), CampaignGenerator (hierarchical
  AAAK pruning), Kent (APO trained policy), adaptmem (encoder
  fine-tune). Four agreements: verbatim storage as base layer, no
  LLM in the index path, wings as scope routing, consumption gap
  is real. Divergence is where intelligence above retrieval lives.

  Tactical corrections in the same diff: test count `~1500 → ~1850`,
  sync date `2026-04-27 → 2026-05-10`, fork-ahead count `~16 → ~14`,
  drawer count `151K → ~160K`, setup commands now lead with
  `uv sync --extra dev` (matching the project CLAUDE.md), PR table
  regenerated against `gh pr list` showing 10 open jphein PRs.

  Six new files in `docs/research/` committed alongside the README
  as the citation surface: adaptmem-orthogonal-layers,
  compass_artifact_wf-28bac4e8, compass_artifact_wf-ad108fcc,
  convergent-findings-kostadis-comparison, three-mempalace-consumers,
  three-patterns-for-agent-memory.

  *Files:* `README.md`, `docs/research/adaptmem-orthogonal-layers.md`, `docs/research/compass_artifact_wf-28bac4e8-71d9-4175-837a-d4ad563aec8d_text_markdown.md`, `docs/research/compass_artifact_wf-ad108fcc-3960-4eab-ad5d-234bf365b2f4_text_markdown.md`, `docs/research/convergent-findings-kostadis-comparison.md`, `docs/research/three-mempalace-consumers.md`, `docs/research/three-patterns-for-agent-memory.md`


### Fixed


- **Defense-in-depth metadata sanitizer at the chromadb-client chokepoint** ([`f499814`](https://github.com/techempower-org/mempalace/commit/f499814))
  Companion to the repair.py sanitizers in #1458 / `949cb20`
  (which fixed `_extract_drawers` and `_rebuild_one_collection`).
  A 151,478-drawer rebuild against the canonical palace still
  failed at ~120K drawers with the same `ValueError: Expected
  metadata to be a non-empty dict, got 0 metadata attributes in
  add` from chromadb's `validate_metadata` — the traceback ran
  through `mempalace/backends/chroma.py:add → chromadb
  Collection.add → validate_insert_record_set →
  validate_metadatas → validate_metadata`.

  Even with sanitization at both repair-layer extract points,
  something between the repair-layer sanitizer and chromadb's
  actual write call reshapes the metadatas list — likely
  chromadb's upsert internally splitting into add+update paths,
  or a deeper preprocessing step. Sanitizing at the
  chromadb-client chokepoint catches whatever the upstream path
  misses.

  New helper `ChromaCollection._sanitize_metadatas_for_chromadb`
  coerces any None or empty-dict entry to
  `{"_repaired_empty_meta": True}` (same sentinel as the repair.py
  paths; searchable via `where={"_repaired_empty_meta": True}`).
  Both `add()` and `upsert()` route through it. Cost is one list
  comprehension per write call — negligible.

  Direct-to-main commit (not via PR) because the in-progress
  151K-drawer rebuild on disks needed the fix live to make
  forward progress; standard PR-review cadence would have stalled
  the rebuild for hours. Defense-in-depth at the chokepoint is
  independently mergeable upstream once the rebuild completes
  and we have time to file it.

  *Files:* `mempalace/backends/chroma.py`


- **Coerce empty + None metadata to sentinel in both rebuild paths** ([`949cb20`](https://github.com/techempower-org/mempalace/commit/949cb20))
  ChromaDB 1.5.x rejects both None and empty-dict entries in the
  `metadatas` list (raises `ValueError: Expected metadata to be a
  non-empty dict`). Two functions in `mempalace/repair.py` construct
  the metadatas list that feeds chromadb's upsert during a rebuild:

  - `_extract_drawers` (around line 139) — extracts drawers from
    sqlite ground truth for rebuild; passes them straight through.
  - `_rebuild_one_collection` (around line 816) — collects the
    extracted drawers and calls `col.upsert(...)`.

  Both were vulnerable to the same ValueError, which would abort
  a multi-hour palace rebuild ~80% of the way through if a
  historical drawer had a sparse metadata row. Mempalace drawers
  always carry at least wing/room, so this is defensive against
  corruption in `embedding_metadata` or pre-rooms-and-wings data.

  Fix coerces both None and empty-dict entries to a sentinel
  `{"_repaired_empty_meta": True}` that satisfies chromadb's
  validator AND is discoverable later via
  `where={"_repaired_empty_meta": True}` so an operator can find
  and investigate the rows the rebuild papered over.

  The `_extract_drawers` slice is covered by upstream PR #1459;
  the `_rebuild_one_collection` slice is fork-only — the bug
  surfaces only when a rebuild reaches the upsert path after
  extraction, which is the specific operational shape this fork's
  151K+ drawer palace has been exercising. JP's parallel-session
  work originally landed both fixes on the
  `fix/repair-empty-metadata` branch (filed upstream as #1459 for
  the first slice); cherry-picked onto fork main as `949cb20` so
  both fixes are live on `jphein/mempalace` immediately.

  *Upstream:* [PR #1459](https://github.com/MemPalace/mempalace/pull/1459) (MERGED)
  *Files:* `mempalace/repair.py`


- **Route Stop/PreCompact hooks through palace-daemon/clients/hook.py** ([`42ded2e`](https://github.com/techempower-org/mempalace/commit/42ded2e))
  Replaces the bash wrapper invocation pattern in
  `.claude-plugin/hooks/hooks.json` with a single Python entrypoint
  via the daemon's hook client. Both Stop and PreCompact now invoke
  `python3 /home/jp/Projects/palace-daemon/clients/hook.py` with
  explicit `--hook stop --harness claude-code` /
  `--hook precompact --harness claude-code` arguments and a 30s
  timeout.

  Description on the manifest names this the 'post-2026-05-11
  split-brain fix' — the daemon's hook client now owns the routing
  decision (daemon vs local) instead of forking it across two
  bash scripts that previously made independent decisions about
  where to send the work. Hooks weren't firing reliably under the
  previous shape; the staged file (`hooks.json.layer2-staged`,
  created 2026-05-11 06:01) just needed promotion.

  The previously-active `mempal-stop-hook.sh` and
  `mempal-precompact-hook.sh` stay in the tree — they're still
  tested by `tests/test_claude_plugin_hook_wrappers.py` and may be
  invoked by non-Claude-Code agents through different paths.
  They're alternate invocation surfaces, not dead code.

  Fork-only deployment config: the absolute path
  `/home/jp/Projects/palace-daemon/clients/hook.py` is specific
  to JP's homelab layout. Won't go to upstream as-is; the path
  shape would need to become discovery-based first (similar to
  how `MEMPALACE_PYTHON` + `$PLUGIN_ROOT/venv/bin/python3` +
  system fallback works in CLAUDE.md row 19's venv-aware
  resolution pattern).

  *Files:* `.claude-plugin/hooks/hooks.json`


### Performance


- **Bulk pre-fetch already-mined set instead of N WHERE queries in mine_convos** ([`248854a`](https://github.com/techempower-org/mempalace/commit/248854a))
  Replaces the N+1 `col.get(where={"source_file": <path>}, ...)`
  per-conversation pattern in `mempalace/convo_miner.py:mine_convos`
  with a single bulk pre-fetch — `col.get(where={"source_file":
  {"$in": [<all paths>]}})` returns all already-mined paths in one
  query, then the per-conversation check becomes a hash-set
  membership test.

  On a ~160K-drawer palace with thousands of Claude Code transcripts
  under mine scope, the old shape spent the bulk of `mine` wall-time
  in chromadb WHERE traversal even when 99% of the conversations
  were already mined. The new shape collapses the upfront-check
  cost from O(N) round-trips to O(1).

  The `bulk_check_mined()` helper this PR exercises was Row 1 of
  the original CLAUDE.md fork-ahead inventory — first noted as
  fork-only on 2026-04-10, finally pushed upstream as the standalone
  perf change once the helper had been battle-tested through ~6 weeks
  of fork-side mining.

  *Tests:* 28 convo_miner tests pass; full suite 1828/1828 (pre-merge baseline)
  *Upstream:* [PR #1474](https://github.com/MemPalace/mempalace/pull/1474) (MERGED)
  *Files:* `mempalace/convo_miner.py`


## [2026-05-07]


### Added


- **daemon-route `mempalace status` / `search` / `mine` when PALACE_DAEMON_URL is set** ([`22ef562`](https://github.com/techempower-org/mempalace/commit/22ef562))
  Companion to the `mcp_server` routing in commit `41359ba`. Closes
  the last desktop-side path that opened a local chromadb client.

  Adds `_daemon_strict()`, `_call_daemon_tool()`,
  `_post_daemon_mine_cli()` helpers in `cli.py` mirroring the gate
  already in `mempalace.hooks_cli` and `mempalace.mcp_server`.
  `cmd_status`, `cmd_search`, `cmd_mine` route through the daemon
  when `PALACE_DAEMON_URL` is set:

  - Read paths (`status`, `search`) → JSON-RPC `tools/call` against
    the daemon's `/mcp` endpoint. Output is formatted to match
    the local `miner.status` / `searcher.search` printers — same
    human-readable shape, with the daemon URL surfaced in the
    header so the reader knows which view they're looking at.

  - Write path (`mine`) → POST `/mine` (same endpoint
    `hooks_cli._post_daemon_mine` already uses). CLI-friendly
    errors print to stderr and exit non-zero; hooks_cli's variant
    logs silently because a missed-mine isn't worth crashing a
    hook.

  `--palace <path>` always overrides routing — explicit path
  means the user asked for THAT palace, not the canonical one.

  Local-only commands (`init`, `repair`, `export`, `sweep`,
  `purge`, `mined`, `wakeup`) stay local because they need on-host
  filesystem access (HNSW rebuild, palace dump, sweeper
  deduplication state). When `mempalace-data/` is archived those
  commands will fail with "no palace found" until pointed
  elsewhere with `--palace` — that's the right "your data is at
  the daemon, not local" signpost.

  Live smoke against `<palace-host>:8085`: `mempalace status`
  returns 160,351 drawers, `mempalace search "daemon routing"`
  returns properly-formatted hits.

  *Tests:* 14 new tests in `tests/test_cli_daemon.py` — gate semantics,
`_call_daemon_tool` body shape + JSON-RPC error surfacing,
`_post_daemon_mine_cli` body shape + stderr-on-failure, mine
routing in both projects and convos modes, fall-through-to-local
when env var is unset. Suite 1591 passed (1577 + 14 new).

  *Files:* `mempalace/cli.py`, `tests/test_cli_daemon.py`


- **daemon-route `mcp_server.py` via the `handle_request` JSON-RPC chokepoint** ([`41359ba`](https://github.com/techempower-org/mempalace/commit/41359ba))
  Mirrors the `PALACE_DAEMON_URL` gate that `hooks_cli.py` shipped
  on 2026-04-24 (the daemon-strict fix for the HNSW drift
  incident). Closes the last in-process write path inside
  `mempalace.mcp_server` that bypassed the daemon.

  Adds `_daemon_strict()` and `_forward_to_daemon()` helpers and
  gates at the JSON-RPC chokepoint in `handle_request()`: when
  `PALACE_DAEMON_URL` is set and `PALACE_DAEMON_STRICT != "0"`,
  every method (`initialize`, `tools/list`, `tools/call`, `ping`)
  is forwarded to palace-daemon's `/mcp` proxy and the daemon's
  response is returned verbatim. Notifications skip the network
  round-trip per JSON-RPC spec.

  Single chokepoint at `handle_request` is functionally equivalent
  to per-handler gates — every JSON-RPC method funnels through it
  — and avoids 30+ duplicated branches across the TOOLS dispatch.
  No local chromadb client opens in strict mode. Startup
  `_refresh_vector_disabled_flag()` HNSW probe is skipped when
  daemon-strict (the daemon owns its palace's capacity).

  `tests/conftest.py` updated to scrub
  `PALACE_DAEMON_URL`/`PALACE_DAEMON_STRICT`/`PALACE_API_KEY` at
  module load (matching the existing HOME-redirect pattern) so
  existing local-path tests don't accidentally hit the live
  daemon when run from a shell where the env var is set.

  Pitchable upstream as a single-file replacement for the
  standalone `palace-daemon/clients/mempalace-mcp.py` bridge —
  anyone running `python -m mempalace.mcp_server` with the env
  var set now gets daemon proxying natively.

  Also: `~/.mempalace/config.json` had its `palace_path` key
  removed (was pinning `/home/jp/Projects/mempalace-data/palace`);
  falls back to default `~/.mempalace/palace`. With row 34 also
  shipped, `mempalace-data/` (308 MB) has no live consumers and
  is archivable.

  *Tests:* 15 new tests in `tests/test_mcp_server_daemon.py` — gate
semantics, `_forward_to_daemon` body shape, network-failure
surfacing as JSON-RPC error envelope, forwarded
`initialize`/`tools/call`/error propagation, sentinel TOOLS
patch proving no local handler runs in strict mode. End-to-end
smoke against `<palace-host>:8085` returns 160,351 drawers
from the canonical palace. Suite 1577 passed.

  *Files:* `mempalace/mcp_server.py`, `tests/conftest.py`, `tests/test_mcp_server_daemon.py`


## [2026-05-05]


### Added


- **mempalace mined + purge --source-file (mining management surface)** ([`2e6ced9`](https://github.com/techempower-org/mempalace/commit/2e6ced9))
  Closes the "removing manually mined data" half of JP's
  mining-management ask. Adding is already covered by the existing
  ``mempalace mine <dir>``; this PR adds the symmetric remove +
  list surface.

  ``mempalace purge --source-file <path>`` extends the existing
  purge command with a third filter alongside ``--wing`` and
  ``--room``. Composes with the others (single filter or
  ``$and``). Uses ``collection.delete(where=...)`` — the same
  filtered-delete path shipped by the original purge.

  ``mempalace mined`` is the companion to ``mempalace status``
  that groups by wing × source_file rather than wing × room.
  Answers "which files have I mined into this wing?" so an
  operator can pick targets for ``--source-file`` purge. Honors
  ``--wing`` and ``--limit`` (default 50; ``--limit 0`` shows
  all). Pushes the wing filter into the chromadb ``where``
  clause so a wing-scoped view doesn't scan the full collection
  (Copilot review on jphein/mempalace#4 caught the unfiltered
  sweep). Argparse rejects negative ``--limit`` at parse time
  via a ``_nonneg_int`` validator (also Copilot finding).

  *Tests:* +8 — purge source-file (3) + cmd_mined (3, including dispatch + negative-limit reject) + 2 existing updated
  *Upstream:* [PR #7](https://github.com/MemPalace/mempalace/pull/7)
  *Files:* `mempalace/cli.py`, `tests/test_cli.py`


- **`hook_verbatim_mode` config flag preserves system tags + full tool I/O during transcript ingest** ([`ef98961`](https://github.com/techempower-org/mempalace/commit/ef98961))
  `normalize()` defaults match upstream — system tags, hook chrome,
  Read/Edit/Write tool results, long Bash output, and large
  Grep/Glob match lists are stripped or truncated so chunk
  embeddings don't drift on chrome tokens. That's the right
  default for a search-quality optimization but it also drops
  content a verbatim-archive consumer wants to keep.

  Adds a `hooks.verbatim_mode` opt-in in `config.json`
  (`MempalaceConfig.hook_verbatim_mode`, default `False`).
  `mempalace.convo_miner.mine_convos` reads the flag and passes
  `verbatim=...` through `normalize()` →
  `_try_normalize_json()` → `_try_claude_code_jsonl()` →
  `_extract_content()` → `_format_tool_use()` /
  `_format_tool_result()` / `strip_noise()`. When `verbatim` is
  true: `strip_noise` is a passthrough; Bash commands and
  unknown-tool JSON inputs aren't 200-char truncated; Bash output
  isn't head/tail-collapsed; Grep/Glob match lists aren't capped;
  Read/Edit/Write results are included rather than omitted;
  unknown-tool output isn't byte-capped.

  Other transcript schemas (Codex, Gemini, claude.ai, ChatGPT,
  Slack) didn't truncate to begin with, so they're already
  verbatim — the flag is a no-op for them.

  Daemon path picks up the toggle transparently because the
  daemon spawns `mempalace mine ...` as a subprocess that goes
  through `convo_miner.mine_convos`.

  Backs JP's 2026-05-05 question — "we're not missing any tool
  calls or anything, right?" — without altering the upstream
  default for installs that benefit from chrome-stripped
  embeddings.

  *Tests:* 9 new tests in `tests/test_normalize.py::TestVerbatimMode` —
covers strip_noise passthrough, Bash and unknown-tool input
no-truncation, Read/Edit/Write result inclusion, Bash
head/tail no-collapse, Grep/Glob match no-cap, unknown-tool
byte no-cap, full JSONL round-trip, default-off contract, and
config-file readback. Suite total 1562 passed.

  *Files:* `mempalace/config.py`, `mempalace/convo_miner.py`, `mempalace/normalize.py`, `tests/test_normalize.py`


### Changed


- **Drop wing_ prefix from transcript-derived wings to converge with operator mines** ([`86d4700`](https://github.com/techempower-org/mempalace/commit/86d4700))
  The fork-only ``_wing_from_transcript_path`` returned
  ``wing_<project>`` for hook-derived wings, but operator-mined
  content from ``mempalace mine ~/Projects/X`` lands in a bare-name
  wing. Result: every project that had both manual-mined content
  AND hook-mined transcripts had its drawers split between
  ``wing_X`` and ``X`` — silently invisible to a search filtered
  by either name.

  Drop the prefix. Fallback ``wing_sessions`` → ``sessions``
  (which already exists with 2,132 drawers in the canonical
  151K palace, so future fallback content converges with older
  fallback content too).

  One-shot data-side rename also applied to the live palace via
  direct SQL UPDATE on chromadb's ``embedding_metadata`` table:
  9 wings totaling 36,189 drawers renamed in a single transaction.
  Hyphen normalization (``wing_realm-sigil`` → ``realm_sigil``,
  ``kiyo-xhci-fix`` → ``kiyo_xhci_fix``,
  ``clock-realm-watch`` → ``clock_realm_watch``) bundled in via
  a follow-up SQL pass to converge with the new
  ``normalize_wing_name`` output.

  *Tests:* −2 / +0 (assertions updated to bare-name shape; 9 string literals adjusted)
  *Upstream:* [PR #9](https://github.com/MemPalace/mempalace/pull/9)
  *Files:* `mempalace/hooks_cli.py`, `tests/test_hooks_cli.py`


- **Retire mempalace_session_recovery collection + read tool** ([`0b945e1`](https://github.com/techempower-org/mempalace/commit/0b945e1))
  Follow-up to drop-checkpoint-write-path. With nothing writing
  to the recovery collection anymore (hooks moved to verbatim-only
  on the parent branch), the read paths and migration code that
  fed it become dead. Delete them.

  Removed in mempalace/:
  ``_SESSION_RECOVERY_COLLECTION`` / ``get_session_recovery_collection``
  / ``_CHECKPOINT_TOPICS`` (palace.py); ``_get_session_recovery_collection``
  / ``_recovery_collection_cache`` / topic-routing branch in
  ``tool_diary_write`` / ``tool_session_recovery_read`` handler
  and TOOLS dict registration (mcp_server.py);
  ``migrate_checkpoints_to_recovery`` (migrate.py); ``cmd_repair``
  ``--mode reorganize`` (cli.py).

  Removed in tests/: full ``test_session_recovery.py`` (12
  tests); ``TestMigrateCheckpointsToRecovery`` class
  (test_migrate.py, 6 tests); ``TestCheckpointRouting`` and
  ``TestSessionRecoveryRead`` classes (test_mcp_server.py).

  Removed in docs/: ``mempalace_session_recovery_read`` section
  from ``website/reference/mcp-tools.md``.

  Production data on disk was untouched by this code change.
  A separate one-shot operation deleted the collection
  (``client.delete_collection('mempalace_session_recovery')``)
  after dumping its 1,032 archived entries to
  ``~jp/backups/mempalace_session_recovery-2026-05-05.json``
  on disks. Also referenced from the
  ``2026-05-05-verbatim-only-design.md`` spec.

  *Tests:* −18 (12 from test_session_recovery.py + 6 from test_migrate.py)
  *Upstream:* [PR #8](https://github.com/MemPalace/mempalace/pull/8)
  *Files:* `mempalace/palace.py`, `mempalace/mcp_server.py`, `mempalace/migrate.py`, `mempalace/cli.py`, `website/reference/mcp-tools.md`, `tests/test_session_recovery.py`, `tests/test_migrate.py`, `tests/test_mcp_server.py`


- **Drop hook-side checkpoint diary writes — verbatim-only architecture** ([`69768fc`](https://github.com/techempower-org/mempalace/commit/69768fc))
  The Stop hook used to do two things on each fire: (a) write a
  1KB checkpoint summary diary entry into the dedicated
  ``mempalace_session_recovery`` collection AND (b) auto-mine the
  verbatim transcript into ``mempalace_drawers``.

  (a) is redundant once (b) is searchable. Worse, the recovery
  collection had no semantic-search MCP surface — only filter-based
  reads via ``mempalace_session_recovery_read(session_id, agent,
  since/until, wing)``. So checkpoints in it were structurally
  invisible to ``mempalace_search``. Net effect from a user's
  seat: agents (and JP) couldn't find recent session content via
  search even though everything was on disk.

  Drop (a). Verbatim transcripts in ``mempalace_drawers`` carry
  every word a checkpoint summary would have surfaced — searching
  IS the recovery query.

  ``hook_stop`` silent path: removed ``_save_diary_direct`` call,
  save marker advances unconditionally on each fire, ``systemMessage``
  shape changes from ``"✦ N memories woven into the palace —
  themes"`` to ``"✦ Transcript ingest triggered (wing=...)"``.
  Failure detection moves to daemon-side observability (hook.log
  + systemd journal).

  ``hook_precompact``: removed the recovery-marker write. Mine +
  compaction proceed unchanged.

  Also deleted the now-unused ``_save_diary_direct`` (~120 LOC)
  and its dependencies ``_extract_themes`` + ``_THEME_STOPWORDS``
  (~30 LOC). No remaining callers.

  Ships the architecture spec at
  ``docs/superpowers/specs/2026-05-05-verbatim-only-design.md``.

  *Tests:* −4 ratchet + 4 updated (4 hook tests + 1 OSError test mock _ingest_transcript instead of _save_diary_direct, expect new systemMessage shape; 3 new tests for traversal-rejected, wrong-extension-rejected, wing-derivation-correct)
  *Upstream:* [PR #6](https://github.com/MemPalace/mempalace/pull/6)
  *Files:* `mempalace/hooks_cli.py`, `tests/test_hooks_cli.py`, `docs/superpowers/specs/2026-05-05-verbatim-only-design.md`


### Fixed


- **Preserve dashed project names in transcript-derived wings** ([`d76134d`](https://github.com/techempower-org/mempalace/commit/d76134d))
  Two findings from Copilot review on jphein/mempalace#9 that
  surfaced a real bug: the previous primary regex's
  ``encoded.rsplit('-', 1)[-1]`` rule collapsed
  ``-home-jp-Projects-realm-watch`` → ``watch`` instead of
  preserving ``realm-watch``. Reorder the resolution: try the
  explicit ``-Projects-<name>`` segment FIRST (preserves dashes),
  fall back to the last-dash-token only when the path is in a
  non-Projects layout (``~/dev/<parent>/<project>``,
  ``~/Users/<user>/<folder>/<project>``).

  Also routes the result through
  ``mempalace.config.normalize_wing_name`` (lowercases, replaces
  spaces/hyphens with underscores) so hook-derived wings match
  operator-mined wing names exactly. Same project mined two ways
  now produces one wing.

  Net behavior: ``-Projects-realm-watch`` → ``realm_watch``
  (matches what ``mempalace mine ~/Projects/realm-watch`` produces
  via ``normalize_wing_name(convo_path.name)``).

  *Tests:* +4 — dashed-project, dashed-project-uppercase, operator-mine-convergence assertion
  *Upstream:* [PR #10](https://github.com/MemPalace/mempalace/pull/10)
  *Files:* `mempalace/hooks_cli.py`, `tests/test_hooks_cli.py`


- **Restore transcript ingest via daemon /mine when PALACE_DAEMON_URL is set** ([`09d2ca6`](https://github.com/techempower-org/mempalace/commit/09d2ca6))
  Daemon-strict mode (introduced 2026-04-24 in commits ``8c90c0f``
  + ``0e97b19`` to fix the HNSW drift incident) skipped all three
  local mining paths when ``PALACE_DAEMON_URL`` was set, on the
  assumption a daemon-side writer would do the work instead. The
  diary-checkpoint half got that writer via ``/silent-save``, but
  the transcript-ingest half did not. So for ~11 days every Claude
  Code Stop hook left a checkpoint summary in the recovery
  collection and zero verbatim transcript drawers in
  ``mempalace_drawers``. ``mempalace_search`` lost visibility into
  recent sessions even though MCP, daemon, and HNSW were all
  healthy.

  Replace the three skip-and-bail branches
  (``_maybe_auto_ingest``, ``_mine_sync``, ``_ingest_transcript``)
  with POSTs to the daemon's existing ``/mine`` endpoint via a new
  ``_post_daemon_mine()`` helper. Daemon-side path translation
  (so a remote daemon can find client-side paths at its own mount
  points) handled via a companion palace-daemon PR introducing
  ``PALACE_DAEMON_PATH_MAP``.

  Behavior change: transcript ingest now routes to the project
  wing derived via ``_wing_from_transcript_path()``. Replaces
  hardcoded ``"sessions"``; produces e.g. ``wing_memorypalace`` /
  ``wing_realmwatch`` per transcript. (Subsequently dropped the
  ``wing_`` prefix in commit ``86d4700``.)

  Companion: jphein/palace-daemon#1 ``feat(/mine): translate
  client-side paths via PALACE_DAEMON_PATH_MAP``, merged
  2026-05-05.

  *Tests:* +6 — _post_daemon_mine (URL/body/api-key/error paths) + daemon-routed branches in all three mining functions
  *Upstream:* [PR #2](https://github.com/MemPalace/mempalace/pull/2)
  *Files:* `mempalace/hooks_cli.py`, `tests/test_hooks_cli.py`


## [2026-05-03]


### Fixed


- **`cfg.init()` no longer materializes chunking defaults into `config.json`** ([`6ce37c0`](https://github.com/techempower-org/mempalace/commit/6ce37c0))
  `cfg.init()` was unconditionally writing ``chunk_size: 800``,
  ``chunk_overlap: 100``, and ``min_chunk_size: 50`` into
  ``config.json`` on first run. The values match ``miner.py``'s
  module-level constants but conflict with ``convo_miner.py``'s
  stricter ``MIN_CHUNK_SIZE = 30`` floor — and ``convo_miner.py``
  lines 427-431 explicitly distinguishes "user has tuned this"
  from "user is on defaults" by checking
  ``_file_config.get("min_chunk_size") is None``. Materializing
  the value as a default broke that detection: any user who ran
  ``mempalace init`` then mined conversations would silently lose
  exchanges shorter than 50 characters, even though the convo
  miner's intended floor is 30.

  Surfaced by a pytest fixture leak. ``tests/conftest.py:21-27``
  redirects ``HOME`` to a session-tmp directory so tests don't
  trash the real ``~/.mempalace``. The first test that calls
  ``cmd_init`` writes the bloated default config into the
  session-tmp ``~/.mempalace``, and downstream
  ``test_convo_miner`` runs (in-process, same session) then read
  ``min_chunk_size: 50`` and skip the test fixture's ~30-char
  exchanges entirely. Both tests pass in isolation; the second
  fails when chained.

  Fix: drop the three chunking keys from ``cfg.init()``'s
  default-config-write. The
  ``MempalaceConfig.chunk_size``/``.chunk_overlap``/``.min_chunk_size``
  properties already provide the right fallbacks via
  ``_file_config.get(key, default)`` when the key is absent.
  Users who want to tune chunking still set the keys explicitly;
  the contract ``convo_miner.py`` relies on (``is None`` ⇔
  "untuned") is restored.

  Same fix pushed to the open #1024 PR branch (squash-merged
  upstream) so the bug doesn't get reintroduced when #1024
  merges. Amends fork-ahead row 17.

  *Tests:* 1548/1548 (was 1546/1548 with 2 isolation failures in test_convo_miner)
  *Upstream:* [PR #1024](https://github.com/MemPalace/mempalace/pull/1024) (MERGED)
  *Files:* `mempalace/config.py`


## [2026-04-27]


### Changed


- **Retire the `kind=` filter — structural split made it inert** ([`7ba28dc`](https://github.com/techempower-org/mempalace/commit/7ba28dc))
  Phases A–E of the checkpoint collection split (2026-04-25 → 2026-04-26)
  moved every Stop-hook auto-save checkpoint drawer to the dedicated
  ``mempalace_session_recovery`` collection. Empirical check on the
  canonical 151K palace: ``mempalace_drawers`` has zero
  ``topic=checkpoint`` and zero ``topic=auto-save`` drawers; recovery
  collection holds 763. The ``kind=`` post-filter was filtering nothing.

  Deleted: ``_CHECKPOINT_TOPICS`` (moved to ``palace.py`` for write-side
  routing), ``_is_checkpoint_drawer``, ``_apply_kind_text_filter``, the
  ``max(n*20, 100)`` over-fetch hack (back to standard ``n_results * 3``),
  the ``kind=`` parameter on ``search_memories`` / ``build_where_filter`` /
  CLI ``search`` / ``mempalace_search`` MCP tool input_schema, and
  ``TestCheckpointFilter`` (9 tests). Companion fix in
  [palace-daemon](https://github.com/jphein/palace-daemon/commit/4a318d3)
  (v1.7.1) drops ``kind=`` from ``/search`` and ``/context`` HTTP routes.

  *Tests:* −9 (TestCheckpointFilter deleted; suite at 1500)
  *Files:* `mempalace/searcher.py`, `mempalace/mcp_server.py`, `mempalace/palace.py`, `mempalace/migrate.py`, `mempalace/layers.py`, `tests/test_searcher.py`


- **Hoist CLOSET_RANK_BOOSTS to module level + record VecRecall ablation finding** ([`3cb03f3`](https://github.com/techempower-org/mempalace/commit/3cb03f3))
  Two-step refactor + measurement. First (commit ``f558d3c``):
  hoist ``CLOSET_RANK_BOOSTS = [0.40, 0.25, 0.15, 0.08, 0.04]`` and
  ``CLOSET_DISTANCE_CAP`` from inside ``search_memories`` to module
  scope so they can be tuned from the outside (env var, config flag,
  or in-process patch for A/B benchmarking) without touching the
  function. No behavior change; pure ablation enablement.

  Then (commit ``3cb03f3``): A/B ablation against the 151K canonical
  palace (12-probe set covering recent fork-side decisions + mined-file
  content). Closet boost fires on ~20% of result rows, concentrated
  in queries whose answer lives in mined files; closets are sparse on
  chat-transcript queries (most fork-side decisions). When the boost
  fired, it re-ordered chunks within a single source file rather than
  displacing right answers with wrong ones — i.e. VecRecall's critique
  ([discussions/1129](https://github.com/MemPalace/mempalace/discussions/1129),
  "org-layer in retrieval path drops R@5") did not reproduce here.
  Hybrid degrades to effectively pure-vector for transcript queries
  and re-ranks within-file chunks for mined-file queries; neither
  shape matches the failure mode VecRecall is fixing. Findings noted
  in the comment block above the constants so future-us doesn't have
  to re-run the experiment.

  *Files:* `mempalace/searcher.py`


### Fixed


- **Strip embedded API key from .claude-plugin/ manifests; rely on env inheritance** ([`9f91e18`](https://github.com/techempower-org/mempalace/commit/9f91e18))
  ``.claude-plugin/.mcp.json`` and ``.claude-plugin/hooks/hooks.json``
  shipped with a real (rotated) API key embedded as a literal in the
  manifest's ``env`` block, plus my homelab daemon URL. Both are
  committed plugin templates that get pulled into every plugin install.

  Fix in two commits: ``8119149`` reverted both manifests to the
  upstream-shape (no env block, in-process MCP), then ``9f91e18``
  restored daemon-routing on ``.mcp.json`` (URL + path) but **without**
  the embedded credential — ``PALACE_API_KEY`` now inherits at runtime
  from ``~/.claude/settings.local.json``'s ``env`` block (which
  Claude Code passes to spawned MCP servers and hooks).

  Net: my fork-main carries the daemon-routed config matching production
  deployment; the literal credential lives one place only (gitignored
  ``settings.local.json``); future plugin installs inherit env rather
  than carrying a stale embedded key. Companion to palace-daemon
  [PR #12](https://github.com/rboarescu/palace-daemon/pull/12) which
  fixes the same class of embedded-default in ``clients/palace-mode``.

  *Files:* `.claude-plugin/.mcp.json`, `.claude-plugin/hooks/hooks.json`


## [2026-04-26]


### Added


- **Canonical YAML manifest + renderer for fork-ahead docs** ([`5a01aec`](https://github.com/techempower-org/mempalace/commit/5a01aec))
  The fork-ahead narrative previously lived (and drifted) across four
  hand-edited files: README's fork-change-queue table, CLAUDE.md's row
  inventory, FORK_CHANGELOG.md, and the promises tracker. New
  ``docs/fork-changes.yaml`` is now the canonical source; running
  ``scripts/render-docs.py`` regenerates FORK_CHANGELOG.md.
  ``scripts/check-docs.sh`` extended with a render-parity check that
  detects YAML→FORK_CHANGELOG drift, plus the existing test-count /
  commit-hash / upstream-PR-state checks. Researched towncrier, scriv,
  git-cliff, antsibull-changelog — none do single-source →
  multi-target render in this shape. README/CLAUDE/promises
  rendering planned for follow-on commits with marker-based
  insertion.

  *Files:* `docs/fork-changes.yaml`, `scripts/render-docs.py`, `scripts/check-docs.sh`, `FORK_CHANGELOG.md`, `CLAUDE.md`


- **Phase D migration + PreCompact recovery write** ([`42817d7`](https://github.com/techempower-org/mempalace/commit/42817d7))
  ``migrate_checkpoints_to_recovery(palace_path, batch_size=1000)`` walks
  the main collection in pages, filters drawers with topic in
  ``_CHECKPOINT_TOPICS`` in Python (avoids the chromadb 1.5.x ``$in``/``$nin``
  filter-planner bug), copies them to the recovery collection
  (preserving IDs + metadata), then deletes from main. Idempotent —
  re-running on a fully-reorganized palace returns 0. Add-then-delete
  order: a crash mid-migration leaves a duplicate, not a loss.
  Wired into ``mempalace repair --mode reorganize`` for explicit operator
  runs. PreCompact incorporated — ``hook_precompact`` now writes a
  session-recovery marker mirroring Stop, so context-compaction events
  leave a queryable timestamp in the recovery collection rather than
  nothing. Failures are non-fatal (logged; mining + compaction still
  proceed).

  *Tests:* 6 in TestMigrateCheckpointsToRecovery + 1 in test_hooks_cli
  *Files:* `mempalace/migrate.py`, `mempalace/cli.py`, `mempalace/hooks_cli.py`, `tests/test_migrate.py`


- **Surface drawer_id in search/diary/recovery payloads** ([`9a8bb77`](https://github.com/techempower-org/mempalace/commit/9a8bb77))
  ChromaDB's primary key was always returned by ``query()`` and ``get()``
  but never plumbed into result-building loops; consumers (e.g.
  familiar.realm.watch's citation-popover loop) couldn't link a hit
  back to the underlying drawer. Three call sites updated for parity:
  ``searcher.search_memories`` (vector path + sqlite BM25 fallback),
  ``mcp_server.tool_session_recovery_read``, ``mcp_server.tool_diary_read``.
  Defensive zip with id-pad: production chromadb always returns ids,
  but several test mocks omit them — pad with ``None`` when absent so
  existing fixtures keep working without touching N tests.

  *Tests:* 1 integration + 1 inline assertion
  *Files:* `mempalace/searcher.py`, `mempalace/mcp_server.py`, `website/reference/mcp-tools.md`


- **scripts/deploy.sh — one-command Syncthing-aware redeploy** ([`8252025`](https://github.com/techempower-org/mempalace/commit/8252025))
  Single command does the right shape: push fork main → wait for
  Syncthing to reach ``/mnt/raid/projects/memorypalace`` on the deploy
  host → ``systemctl --user restart palace-daemon`` → poll ``/health`` →
  ssh-import-check that today's fork-ahead surface is loaded.
  Replaces a three-step manual ritual that was easy to get wrong
  (e.g. ``pip install --upgrade`` was a no-op on the editable install).

  *Files:* `scripts/deploy.sh`


### Changed


- **Cherry-pick #1094 — coerce None metadatas at chromadb boundary** ([`43d728d`](https://github.com/techempower-org/mempalace/commit/43d728d))
  Fork main was carrying the per-site ``meta = meta or {}`` guards
  from #999 in eight read paths but didn't have the boundary
  coercion that closes the issue once for all callers. The typed
  ``QueryResult``/``GetResult`` contract declares
  ``metadatas: list[dict]``, never ``list[Optional[dict]]`` — so
  every call site that forgot the per-site guard was a latent
  ``AttributeError``. #1094 (open upstream, jp-authored) coerces
  at ``ChromaCollection.query()`` / ``.get()`` so downstream
  callers always receive ``list[dict]``. Per-site guards retained
  as belt-and-suspenders for paths that might bypass the typed
  wrappers. Three same-family fork-ahead PRs (#1198, #1201, #1083
  review) all pointed at gaps that would have been impossible if
  this pattern had been in place.

  *Tests:* 6 in test_backends.py (mixed/all-None inner lists, padding regression, get-without-metadatas)
  *Upstream:* [PR #1094](https://github.com/MemPalace/mempalace/pull/1094) (OPEN)
  *Files:* `mempalace/backends/chroma.py`, `tests/test_backends.py`


- **Cherry-pick #1087 rewrite — collection.delete(where=) instead of nuke-and-rebuild** ([`366a9ad`](https://github.com/techempower-org/mempalace/commit/366a9ad))
  Fork main had been carrying ``cmd_purge``'s nuke-and-rebuild
  shape (extract survivors, ``shutil.rmtree``, recreate, re-insert).
  Cherry-picked the post-review rewrite from PR #1087's branch:
  ``ChromaBackend.get_collection`` + ``col.delete(where=...)``.
  The race in #521 is on the upsert path
  (``updatePoint`` / ``repairConnectionsForUpdate``) — filter-delete
  doesn't reach it. Five fixes from @igorls's review now apply to
  our own purge: embedding function preserved, no rmtree window,
  routes through the backend, ``confirm_destructive_action`` reused,
  end-to-end test covers the embedding-fn-survival path.

  *Tests:* 5 in test_cli.py (TestCmdPurge + e2e)
  *Upstream:* [PR #1087](https://github.com/MemPalace/mempalace/pull/1087) (OPEN)
  *Files:* `mempalace/cli.py`, `tests/test_cli.py`


### Fixed


- **Integrity gate prevents quarantine_stale_hnsw from destroying healthy indexes** ([`645ba20`](https://github.com/techempower-org/mempalace/commit/645ba20))
  Previous behavior fired whenever ``sqlite_mtime - hnsw_mtime`` exceeded
  the (lowered, in #1173) 300s threshold. ChromaDB 1.5.x flushes HNSW
  asynchronously and a clean shutdown does not force-flush, so the
  on-disk HNSW is always meaningfully older than ``chroma.sqlite3`` —
  that's the steady state, not corruption. Quarantine renamed valid
  HNSW segments on every cold-start; chromadb created empty replacements;
  vector recall went to 0/N until rebuild. Confirmed in production on
  the disks daemon journal 2026-04-26 06:56:45: three of three healthy
  253MB segments quarantined on cold-start with 538-557s gaps. Fix:
  stage 2 integrity gate sniffs the chromadb segment metadata file
  for its protocol/terminator bytes (PROTO ``\x80`` head, STOP ``\x2e``
  tail) and a non-trivial size, **without deserializing**. Healthy
  segment with mtime drift → keep in place; truncated/zero-filled →
  quarantine.

  *Tests:* 4 in test_backends.py (renames-corrupt, leaves-healthy-with-drift, leaves-no-metadata, renames-truncated)
  *Upstream:* [PR #1173](https://github.com/MemPalace/mempalace/pull/1173) (MERGED)
  *Files:* `mempalace/backends/chroma.py`, `tests/test_backends.py`


### Performance


- **Cherry-pick #1085 — batch ChromaDB inserts in miner (10–30× faster)** ([`6be6fff`](https://github.com/techempower-org/mempalace/commit/6be6fff))
  Cherry-picked from upstream PR
  [#1085](https://github.com/MemPalace/mempalace/pull/1085) (@midweste,
  OPEN as of 2026-04-26). New ``_build_drawer()`` helper + ``add_drawers()``
  batch-insert path; ``process_file`` hands the full chunk list to
  ``add_drawers`` instead of looping per-chunk. Hoists ``datetime.now()``
  and ``os.path.getmtime()`` to file-level (2 syscalls per file instead
  of 2N). Reported 10–30× mining speedup upstream. Fork-side resolution
  preserved fork's existing ``DRAWER_UPSERT_BATCH_SIZE=1000``; aliased
  upstream's ``CHROMA_BATCH_LIMIT`` to it. **2026-05-16:** #1085 was
  closed by @midweste, superseded by merged upstream
  [#1185](https://github.com/MemPalace/mempalace/pull/1185) (wider
  scope: same batching + optional GPU acceleration). The fork-side
  cherry-pick is now a no-op against develop; drop on next sync.
  **2026-05-24:** reassessed and kept — *absorbed into fork
  architecture*. Over the 73 commits to ``miner.py``,
  ``convo_miner.py``, and ``format_miner.py`` since the cherry-pick
  landed, the fork built on top of these primitives in ways
  upstream #1185 does not provide:

  1. ``add_drawers()`` is a fork-only public API
     (``mempalace/miner.py``). Upstream #1185 inlined batching into
     ``process_file`` and exposed no public batch function. The
     fork's ``add_drawers`` returns the fork-only
     ``(added, batch_ids, warnings)`` tuple wired to room-taxonomy
     validation (#86) and is consumed by ``test_room_taxonomy.py``.
  2. ``DRAWER_UPSERT_BATCH_SIZE`` / ``CHROMA_BATCH_LIMIT`` are
     fork-only sub-batching knobs. Upstream does one giant upsert
     per file (OOM risk on pathological files); the fork
     sub-batches in groups of 1000. The knob is referenced from
     ``miner.py``, ``convo_miner.py``, and ``format_miner.py``,
     and monkeypatched by ``test_miner.py`` /
     ``test_convo_miner_unit.py`` to drive the sub-batch loops.
  3. ``_build_drawer_metadata`` carries fork-only Tier 6a
     extensions (``line_start``, ``line_end``, ``content_date``)
     that closet pointers depend on. Tested at
     ``tests/test_miner.py``.

  Net: the cherry-pick is no longer redundant with upstream and
  must not be dropped. Closes
  [#165](https://github.com/techempower-org/mempalace/issues/165).

  *Upstream:* [PR #1085](https://github.com/MemPalace/mempalace/pull/1085) (CLOSED)
  *Files:* `mempalace/miner.py`


## [2026-04-25]


### Added


- **Phases A–C of the checkpoint collection split** ([`e266365`](https://github.com/techempower-org/mempalace/commit/e266365))
  New ``mempalace_session_recovery`` collection adapter
  (``_SESSION_RECOVERY_COLLECTION`` + ``get_session_recovery_collection``
  in ``palace.py``); ``tool_diary_write`` routes ``topic in _CHECKPOINT_TOPICS``
  to it. New ``mempalace_session_recovery_read`` MCP tool reads recovery
  collection only with optional filters (session_id, agent, since,
  until, wing, limit). Promoted from "future work" to "necessary" by
  the same-day Cat 9 A/B (``kind=all`` 632 tokens/Q vs ``kind=content``
  3 tokens/Q on the canonical 151K-drawer palace). Design doc at
  ``docs/superpowers/specs/2026-04-25-checkpoint-collection-split.md``.

  *Tests:* 12 across test_session_recovery.py + TestCheckpointRouting + TestSessionRecoveryRead
  *Files:* `mempalace/palace.py`, `mempalace/mcp_server.py`, `tests/test_session_recovery.py`, `tests/test_mcp_server.py`, `website/reference/mcp-tools.md`


### Fixed


- **Gate quarantine_stale_hnsw to once-per-palace-per-process** ([`70c4bc6`](https://github.com/techempower-org/mempalace/commit/70c4bc6))
  ``make_client()`` previously invoked ``quarantine_stale_hnsw`` on every
  reconnect; under steady write load the proactive check kept firing,
  racking up ``.drift-*`` directories every 10–30 minutes. New
  ``ChromaBackend._quarantined_paths: set[str]`` caps it to one fire on
  first open per palace per process. Real cold-start drift still caught
  (replicated/restored palace); real runtime errors still caught via
  palace-daemon's ``_auto_repair``, which calls ``quarantine_stale_hnsw``
  directly and bypasses this gate.

  *Tests:* 2 in test_backends.py (single-fire-per-palace, per-palace independence)
  *Upstream:* [PR #1173](https://github.com/MemPalace/mempalace/pull/1173) (MERGED)
  *Files:* `mempalace/backends/chroma.py`, `tests/test_backends.py`, `tests/conftest.py`


- **palace_graph.build_graph skips None metadata** ([`5fd15db`](https://github.com/techempower-org/mempalace/commit/5fd15db))
  ``palace_graph.py:95`` was calling ``meta.get("room", "")`` unconditionally;
  ChromaDB returns ``None`` for legacy/partial-write drawers, taking out
  every consumer of ``build_graph`` (graph_stats, find_tunnels, traverse,
  the daemon's ``/stats``). Caught by palace-daemon's ``verify-routes.sh``
  smoke test. Same family as upstream's #999 None-metadata audit, in a
  read path the audit didn't reach.

  *Upstream:* [PR #1201](https://github.com/MemPalace/mempalace/pull/1201) (MERGED)
  *Files:* `mempalace/palace_graph.py`


- **kind= filter on search_memories excludes Stop-hook checkpoints (transitional)** ([`f9f5cc4`](https://github.com/techempower-org/mempalace/commit/f9f5cc4))
  Three values: ``"content"`` (default, excludes), ``"checkpoint"``
  (recovery/audit only), ``"all"`` (no filter). Two same-day architecture
  corrections: (a) the where-clause filter (``topic $nin [...]``) tripped
  a chromadb 1.5.x filter-planner bug; the exclusion moved to post-filter
  only ([398f42f](https://github.com/jphein/mempalace/commit/398f42f));
  (b) vector top-N is dominated by checkpoints on this palace, so
  post-filter alone empties the result set without aggressive over-fetch
  — pull size raised to ``max(n*20, 100)`` for ``kind != "all"`` (this commit).
  Safety net during the transition; once Phase D ships and existing
  checkpoints migrate, the post-filter and over-fetch hack become
  deletable.

  *Tests:* 9 in TestCheckpointFilter
  *Files:* `mempalace/searcher.py`, `mempalace/mcp_server.py`, `tests/test_searcher.py`


---

## Merged into upstream (recent)


*Trim entries from this list once they're more than ~30 days old.*


*See CHANGELOG.md (upstream) for the full released history.*


- [PR #1024](https://github.com/MemPalace/mempalace/pull/1024) — Configurable chunk_size / chunk_overlap / min_chunk_size — 2026-05-15
- [PR #1173](https://github.com/MemPalace/mempalace/pull/1173) — quarantine_stale_hnsw on make_client + cold-start gate + integrity sniff — 2026-04-26
- [PR #1177](https://github.com/MemPalace/mempalace/pull/1177) — `.blob_seq_ids_migrated` marker guard (closes #1090) — 2026-04-26
- [PR #1198](https://github.com/MemPalace/mempalace/pull/1198) — _tokenize None-document guard in BM25 reranker — 2026-04-26
- [PR #1201](https://github.com/MemPalace/mempalace/pull/1201) — palace_graph.build_graph skips None metadata — 2026-04-26
- [PR #659](https://github.com/MemPalace/mempalace/pull/659) — diary `wing` parameter — 2026-04-23
- [PR #661](https://github.com/MemPalace/mempalace/pull/661) — graph cache with write-invalidation — 2026-04-22
- [PR #673](https://github.com/MemPalace/mempalace/pull/673) — deterministic hook saves — 2026-04-22
- [PR #1021](https://github.com/MemPalace/mempalace/pull/1021) — Claude Code 2.1.114 stdout/silent_save fixes — 2026-04-22
- [PR #999](https://github.com/MemPalace/mempalace/pull/999) — None-metadata guards across read paths — 2026-04-18
- [PR #1000](https://github.com/MemPalace/mempalace/pull/1000) — quarantine_stale_hnsw shipped — v3.3.2
- [PR #1023](https://github.com/MemPalace/mempalace/pull/1023) — PID file guard prevents stacking mine processes — v3.3.2
- [PR #681](https://github.com/MemPalace/mempalace/pull/681) — Unicode checkmark → ASCII — v3.3.2
