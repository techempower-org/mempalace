# Upstream sync, 2026-12-14

Requested by JP 2026-12-14: sync the palace fork with upstream, and keep every fork synced
regularly. Method as on 11-15: cherry-pick, never a whole merge; each pick is `git cherry-pick -x`, so it names its
upstream origin; topic PRs go through the gate (the mempalace suite, a cross-model review, a maintainer's stamp).
Deployment is a separate, later step.

fork-drift now also measures behind growth since this doc (the fork-drift check): it warns once the fork
falls 100 or more commits further behind than on the day this doc lands.

## The window

- Fork: `techempower-org/mempalace` `main` at `7ccbee9e`, 904 ahead of upstream `develop` and 657 behind (merge base
  `602d796c`, 2026-10-13). Upstream's default branch is `develop`; its `main` is the release branch, 169 behind.
- The 11-15 doc triaged upstream `main` up to `4df7b830` (2026-11-12). Since then `develop` has **130 non-merge
  commits** (`git rev-list --no-merges upstream/develop ^4df7b830`). None is already in the fork, by patch identity
  (`git cherry`).
- Each commit was probed alone against `origin/main` (`git cherry-pick --no-commit`): 26 apply cleanly, 104 conflict.
  A conflict often means only that the fork changed the same lines, or that the commit touches a module the fork does
  not have (`fsio.py`, `_source_state.py`, `transcript_cursor.py`, `revisions.py`, `daemon_forward.py`, `lexical.py`,
  `integrity_check.py`).

## How each commit was bucketed

The 11-15 rules, with security and data loss first:

- **now:** a security, privacy or data-loss fix, then a bug or performance fix, in code the daemon path runs
  (palace-daemon imports `mempalace.mcp_server`, the miners, the searcher, the knowledge graph, the embedding layer and
  the pgvector backend), that applies cleanly or is a small port.
- **skip:** backends production does not run (chroma, chroma_sqlite, sqlite_exact, qdrant; production is postgres +
  pgvector) and the chroma/SQLite palace's repair and integrity tooling; upstream CI, changelog, docs and site;
  integrations and benchmarks we do not run (antigravity, cursor, devin, hermes, benchmarks).
- **later:** everything else, each with its reason: ports against code the fork changed, commits that need an upstream
  module the fork lacks, features, test-only commits, Windows-only behaviour, and the upstream hub (HTTP, proxy, light
  server), whose auth work is ported as one topic.

Totals: **now 16** (13 clean, 3 small ports), **skip 47**,
**later 67**.

Extra review (asked for on 2026-12-14): any pick touching the convo miner's incremental path, redaction or
`vault_hashes`, because a silent regression there breaks the mine-lag and palace-secrets CHECKs. In this window that is
`4e82b1ef` (now, topic M) and the convo-miner rows under later. No pick touches redaction or `vault_hashes`.
The extra reviewer is the maintainer who runs the deployed palace (the miner and its CHECKs). Who that is, is recorded
in the maintainers' operations plan, which is private; ask for the review on the topic PR, and the PR waits for it.

## Carried over from 11-15: four security ports, overdue

The 11-15 doc gave these to the sync maintainer, due 2026-11-22. None has landed: no `cherry picked from` trailer and no
port commit on `main`. They are large (951b14bf alone is 32 files and 1350 lines, much of it antigravity, hub and
logstream code the fork does not run), so each is ported by its core-file parts with xreview, not picked whole.
New owner and date: **the security-port owner, by Fri 2026-12-18**, as topic PRs S2 (951b14bf + 1dc2ce4a) and S3
(96169415 + 8dd706ab), after the topics below. The owner is named in the maintainers' operations plan, which is private,
together with the date; a change of owner or date is recorded there and in this paragraph.

| upstream | date | subject | why |
|---|---|---|---|
| `951b14bf` | 2026-11-07 | fix: close five pre-release security gaps found in the 3.12 audit | security; port the core-file parts (miner, llm_client, the no-redirect fetch, the init symlink guard, the safe child) |
| `1dc2ce4a` | 2026-11-08 | fix(security): close three gaps the review of the release blockers found | security follow-up to 951b14bf; port with it |
| `96169415` | 2026-10-17 | fix: make graph reads write nothing of ours, and sanitize every search path | security-adjacent; a large port with 8dd706ab |
| `8dd706ab` | 2026-10-17 | fix: honest graph errors, a sanitizer that says what it changed, typed bookkeeping metadata | security-adjacent; port with 96169415 |

## now

Topic PRs, in this order: 1 privacy and integrity (S), 2 data loss (D), 3 pgvector and embedding memory (P, E),
4 hooks (H), 5 miners (M; with the extra review), 6 search, MCP tools and knowledge graph (Q, K).

| topic | upstream | date | probe | subject | why |
|---|---|---|---|---|---|
| S privacy | `5e48deee` | 2026-12-06 | conflict | fix(embedding): pin the EmbeddingGemma model to one commit (#3101) | integrity: pins EmbeddingGemma to one HF commit, so new upstream weights can't silently mix vectors (port: CHANGELOG conflict) |
| S privacy | `ef181901` | 2026-12-09 | conflict | fix(privacy): turn off ONNX Runtime's 1DS telemetry on import (#3138) | privacy: ONNX Runtime 1.29+ phones home on import; ORT_DISABLE_TELEMETRY=1 by setdefault (port: only the upstream CHANGELOG conflicts) |
| D data loss | `83cb12ac` | 2026-12-01 | clean | fix(search): union dedup keeps drawers that share a source_file (#3087) | search drops results: union dedup keyed on (source_file, chunk_index) admitted one drawer per live-filed source; applies cleanly |
| D data loss | `63b4053e` | 2026-12-13 | clean | fix(exporter): preserve drawers when export paths collide (#3127) | data loss: export no longer overwrites drawers whose paths collide; applies cleanly |
| D data loss | `57e3c31e` | 2026-12-13 | conflict | fix(diary): write the diary_ingest state file atomically (#3012) | data loss: diary_ingest state written atomically (port: small conflict in diary_ingest.py) |
| P pgvector | `ef7e77ad` | 2026-12-06 | clean | fix(pgvector): don't retry a cancelled statement as a lost connection (#3100) | production backend: a cancelled statement is not a lost connection, so it is not retried; applies cleanly |
| E embedding | `23649140` | 2026-12-01 | clean | fix(embedding): turn the CPU memory arena off for EmbeddingGemma sessions (#3085) | memory: CPU arena off for EmbeddingGemma sessions, so a long-running daemon gives back mine-batch memory; applies cleanly |
| H hooks | `02e2a789` | 2026-12-10 | clean | fix(hooks): retry detached mine without job breakaway and log ingest spawn failures (#3143) | fix: ingest spawn failures are logged instead of dropped (the Windows retry is inert on Linux); applies cleanly |
| H hooks | `cd91fc3a` | 2026-12-13 | clean | fix(hooks): treat null transcript paths as absent (#2559) | fix: a null transcript path is absent, not a crash; applies cleanly |
| H hooks | `195d5716` | 2026-12-13 | clean | fix(hooks): skip subagent hand-backs and the resume notice in the checkpoint (#2712) | fix: subagent hand-backs and the resume notice stay out of the checkpoint; applies cleanly |
| M miners | `4e82b1ef` | 2026-12-13 | clean | fix(convo_miner): skip Claude Code workflow state and classifier dumps (#2716) | fix: skips Claude Code workflow state and classifier dumps; applies cleanly; convo miner, so it gets the extra review |
| M miners | `edbca203` | 2026-12-13 | clean | fix: decode git subprocess output as UTF-8 regardless of locale (#2243) | fix: git output decoded as UTF-8 whatever the locale (project_scanner); applies cleanly |
| Q search | `ce1e2db1` | 2026-11-17 | clean | fix(mcp): say a file is a file when mine rejects it in a directory-only mode | fix: the mine tool says a file is a file in a directory-only mode; applies cleanly |
| Q search | `898e7332` | 2026-12-01 | clean | fix(cli): say a file is a file when mine runs in a directory-only mode (#3076) | fix: the CLI says the same; applies cleanly |
| Q search | `eb36043a` | 2026-12-10 | clean | fix(search): extract a question followed by more text on the same line (#2930) | fix: query sanitizer keeps a question followed by more text; applies cleanly |
| K kg | `a3cf8f6a` | 2026-12-13 | clean | fix(kg): return source_file from query_entity (#2458) | fix: query_entity returns source_file (SQLite knowledge graph; AGE keeps its own); applies cleanly |

## later

| upstream | date | probe | subject | why |
|---|---|---|---|---|
| `65e731ba` | 2026-09-02 | clean | test(mcp): regression guard for #2413 process-scoped writer-lease | test-only |
| `e3aad66e` | 2026-09-16 | conflict | fix(convo): preserve source state while transcripts grow | needs _source_state.py, which the fork does not have |
| `62910f80` | 2026-09-22 | conflict | fix(convo): detect timestamp-preserving transcript rewrites | needs _source_state.py, which the fork does not have |
| `c984df24` | 2026-10-04 | conflict | fix(convo): preserve snapshots through bulk scans and read failures | convo miner: the fork's incremental mine (#698) changed this code; port with the extra review |
| `18774cba` | 2026-11-09 | conflict | fix(llm): drop response_format when the endpoint rejects it | fix (drop response_format when the endpoint rejects it): conflicts in llm_client after the fork's consent work (H); port next round |
| `1c65c691` | 2026-11-14 | conflict | fix(mine): journal conversation and diary text before a re-mine replaces it | data loss (journal text before a re-mine replaces it): needs revisions.py and fsio.py, which the fork lacks; a large port with the convo miner, extra review |
| `a0a9c976` | 2026-11-16 | conflict | fix(perf): cap BLAS threads at import and keep light MCP server lazy (#3020) | upstream hub HTTP, proxy or light server; port as one topic with the hub auth work |
| `e225cb67` | 2026-11-16 | conflict | fix(mcp): expose real mcp_server module and fix hub wing/tunnel lookup | conflicts; needs a port |
| `990e0aee` | 2026-11-16 | conflict | fix(searcher): preserve default get_collection kwargs for mock callers | fix, conflicts: needs a port |
| `98514587` | 2026-11-18 | conflict | feat(mcp): serve the lightweight catalog over hub HTTP | feature |
| `2745bc79` | 2026-11-19 | conflict | fix(revisions): keep the palace directory 0700 when the journal creates it | security (palace dir stays 0700 when the journal creates it): needs revisions.py and fsio.py; port with 1c65c691 |
| `700717ce` | 2026-11-19 | conflict | test(mine): a journal failing on the second upsert batch loses nothing | test-only |
| `f379ed49` | 2026-11-19 | conflict | test(miner): synchronize the armed watchdog test with a handshake (#3003) | test-only |
| `8c70e952` | 2026-11-20 | conflict | perf(startup): cache bytecode for the split-package fragments | needs _fragments.py, which the fork does not have |
| `c201f709` | 2026-11-19 | conflict | fix(perf): cap BLAS threads in server entry points, not at import | needs _blas_threads.py, which the fork does not have |
| `8b2deb04` | 2026-11-20 | conflict | fix(convo): address snapshot migration and remount review | needs _source_state.py, which the fork does not have |
| `9a8d7b4c` | 2026-11-20 | conflict | fix(spellcheck): load known names from the registry's people | conflicts; needs a port |
| `daef4782` | 2026-11-21 | conflict | fix(convos): bound source reads and preserve other wings during remine | data loss (bounded source reads, other wings kept during re-mine): needs _source_state.py and fsio.py; the fork's incremental mine (#698) changed this code; port with the extra review |
| `e7395191` | 2026-11-20 | conflict | fix(test): update test for per-request lease lifecycle — address igorls review | test-only |
| `b2ef8fed` | 2026-11-22 | conflict | fix(kg): harden KnowledgeGraph for multi-process SQLite access (#948) | fix, conflicts: needs a port |
| `554382a6` | 2026-11-25 | conflict | perf(mine): scope the post-mine integrity check and run it in a child | needs integrity_check.py, which the fork does not have |
| `2812973f` | 2026-11-25 | conflict | perf(hooks): count Stop-hook messages from a verified append cursor | needs transcript_cursor.py, which the fork does not have |
| `35668852` | 2026-11-25 | conflict | fix(hooks): anchor the transcript cursor on the whole last line | needs transcript_cursor.py, which the fork does not have |
| `e08f6100` | 2026-11-25 | conflict | test(hooks): pin skipping of over-deep transcript lines | test-only |
| `0378ee26` | 2026-11-25 | conflict | fix(integrity): watch the parent's process handle in the Windows heal child | Windows-only behaviour; Linux hosts unaffected |
| `ab9252a3` | 2026-11-26 | conflict | fix(miner): rebuild closets before a file's drawers are marked complete | integrity (closets rebuilt before a file's drawers are marked complete): conflicts in miner.py and palace/writes.py; port next round |
| `b2f5321c` | 2026-11-26 | conflict | feat(diary): file a checkpoint idempotently when the job carries a key | feature |
| `aa18fd94` | 2026-12-01 | conflict | fix(hooks): file linked git worktree sessions under the main checkout (#3035) | fix, conflicts: needs a port |
| `b603385e` | 2026-11-30 | conflict | fix(kg): kg_invalidate reports when no active fact matched (#3011) | fix, conflicts: needs a port |
| `381c01d7` | 2026-12-01 | conflict | fix(wake-up): read recent drawers without opening the Chroma collection (#3037) | fix, conflicts: needs a port |
| `53bd2b3e` | 2026-11-30 | conflict | feat(secret-env): Docker-secret file support for MCP HTTP token + Qdrant key (#2626) (#3081) | hub auth: Docker-secret files for the MCP HTTP token; port with the hub auth topic (Qdrant half skipped) |
| `6d5b9d1f` | 2026-12-01 | conflict | fix: split CJK runs into bigrams for BM25 matching (#3079) | needs lexical.py, which the fork does not have |
| `d29629a0` | 2026-12-01 | conflict | fix(wings): resolve .worktrees keys in wings split (#3040) | conflicts; needs a port |
| `22b17ea0` | 2026-12-01 | conflict | fix(cli): fail closed when a matching live Hub is unhealthy or rejects auth (#2975) | upstream hub HTTP, proxy or light server; port as one topic with the hub auth work |
| `7946e283` | 2026-12-01 | conflict | fix(spellcheck): keep registered project names too (#3067) | conflicts; needs a port |
| `c7b26553` | 2026-12-01 | conflict | fix(hub): serve queued readers during hallway CPU work without admitting writers (#2979) | upstream hub HTTP, proxy or light server; port as one topic with the hub auth work |
| `b8974838` | 2026-11-30 | conflict | fix(convos): report transcripts the miner cannot open instead of dropping them (#3083) | fix (unreadable transcripts reported, not dropped): convo miner, conflicts with #698; port with the extra review |
| `41b46962` | 2026-11-30 | conflict | fix: canonicalize explicit conversation mining wing (#3033) (#3044) | fix (explicit convo mining wing canonicalized): convo miner, conflicts with #698; extra review |
| `b2cd8c59` | 2026-11-30 | conflict | feat: add Aider chat history markdown normalizer (#172) | feature |
| `48a69ccc` | 2026-12-01 | conflict | fix(knowledge_graph): backfill NULL metadata on duplicate add_triple (#1139) | fix, conflicts: needs a port |
| `f32f778d` | 2026-11-30 | conflict | fix: re-key hallways/tunnels on wing-name migration so the graph follows renamed wings (#1939) | conflicts; needs a port |
| `b55134ee` | 2026-12-04 | conflict | feat(deploy): add Windows scheduled-task autostart for the hub (#3108) | Windows-only behaviour; Linux hosts unaffected |
| `26ef3758` | 2026-12-06 | conflict | fix(mcp): forward writes refused by a daemon-held lease to the daemon (#3114) | daemon lease forwarding: the fork serves writes through palace-daemon, a different design; needs daemon_forward.py |
| `ec66cc2c` | 2026-12-06 | conflict | fix(http): answer GET and DELETE on /mcp with 405 Allow: POST (#3095) | upstream hub HTTP, proxy or light server; port as one topic with the hub auth work |
| `69322f54` | 2026-12-06 | conflict | fix(closet): count token usage across request attempts (#3105) | fix, conflicts: needs a port |
| `85468f64` | 2026-12-06 | conflict | fix(windows): run hub task at normal priority (#3117) | Windows-only behaviour; Linux hosts unaffected |
| `614a74c9` | 2026-12-06 | conflict | fix(embedding): preload the CUDA DLLs before the first CUDA session (#3093) | Windows-only behaviour (CUDA DLL preload); Linux hosts unaffected |
| `c66bf199` | 2026-12-06 | conflict | fix(closet): stop retrying truncated model responses (#3104) | fix, conflicts: needs a port |
| `f7f28547` | 2026-12-06 | conflict | test(windows): bump PowerShell subprocess timeout in hub task tests (#3126) | Windows-only behaviour; Linux hosts unaffected |
| `ca943cf5` | 2026-12-09 | conflict | fix(mcp): count hub-forwarded requests as activity for the proxy idle watchdog (#3146) | upstream hub HTTP, proxy or light server; port as one topic with the hub auth work |
| `1c549ea6` | 2026-12-10 | conflict | fix(mcp): preserve literal text in structured palace searches (#3128) | fix (structured searches keep literal text): conflicts in query_parser, which the fork reworked (PQL topic A); port next round |
| `b1b28277` | 2026-12-10 | conflict | fix(windows): allocate temporary files and directories without the tempfile name sweep (#3135) | Windows-only behaviour; Linux hosts unaffected |
| `bb5c9d65` | 2026-12-10 | conflict | fix: call Claude plugin hooks directly on Windows (#1713) | Windows-only behaviour; Linux hosts unaffected |
| `28895392` | 2026-12-10 | conflict | fix(cli): exit nonzero when mempalace migrate fails and clarify CLI recovery output | fix, conflicts: needs a port |
| `71838241` | 2026-12-13 | conflict | fix(spellcheck): keep quoted and bracketed names as written (#3150) | conflicts; needs a port |
| `0994de37` | 2026-12-13 | conflict | fix(convo): classify exchange rooms per chunk and demote generic technical tokens (#2986) | fix (exchange rooms per chunk): convo miner classification, conflicts; extra review |
| `3a6f93ff` | 2026-12-13 | clean | test(kg): cover invalidate interval bounds (#1444) | test-only |
| `6f851d7f` | 2026-12-13 | clean | test: make search_no_results assertion deterministic (#547) | test-only |
| `4cf9a205` | 2026-12-13 | conflict | test: stop tiny-anchor cursor property test from generating undetectable edits (#3142) | test-only |
| `9beef20b` | 2026-12-13 | conflict | fix(convo_miner): tighten workflow artifact filter, terminal noise ratio, and hyphenated tokens | fix (workflow artifact filter): convo miner, conflicts; take after 4e82b1ef, extra review |
| `ad3b032a` | 2026-12-13 | clean | perf(logstream): index selective pages by append order (#3121) | perf in the agent logstream (376 lines), not the daemon path; take with a logstream topic |
| `db8f2a3b` | 2026-12-13 | conflict | perf(mcp): bound drawer pagination by page size (#3120) | fix, conflicts: needs a port |
| `acd03463` | 2026-12-13 | conflict | test(mcp): cover server/discover bypassing the HTTP request lock (#3088) | test-only |
| `1f664f79` | 2026-12-13 | conflict | fix(search): keep vector distances for union BM25 hits (#2784) | with 83cb12ac: union BM25 hits keep vector distances; conflicts, needs a port |
| `b4df194d` | 2026-12-13 | conflict | fix(embedding): co-locate ONNX external data when the HF cache shards blobs (#2606) | fix, conflicts: needs a port |
| `4937f754` | 2026-12-13 | conflict | fix(mcp): follow entity/topic tunnels by validating rooms the way create_tunnel writes them (#3028) | fix (tunnel follow validates rooms as create_tunnel writes them): conflicts in tools_read; port next round |
| `350f9329` | 2026-12-13 | conflict | fix(train): address review feedback on logstream snapshot, sentinel SQL, and ONNX staging | fix, conflicts: needs a port |

## skip

| upstream | date | probe | subject | why |
|---|---|---|---|---|
| `b41392fa` | 2026-09-15 | clean | docs: add a macOS LaunchAgent template and document ProcessType | upstream docs, changelog or site; the fork keeps its own |
| `38e131c1` | 2026-09-15 | conflict | docs(changelog): reference #2507 | upstream docs, changelog or site; the fork keeps its own |
| `b11fe977` | 2026-09-15 | conflict | style: ruff format test_mcp_http_transport | formatting of an upstream test |
| `c9a9e594` | 2026-10-04 | conflict | docs(convo): explain source freshness and legacy reprocessing | upstream docs |
| `9e3c41e0` | 2026-11-12 | conflict | fix(sqlite): index logical drawer lookups on large palaces | a backend production does not run (production is postgres + pgvector) |
| `02aa910a` | 2026-11-13 | conflict | chore(deps): bump docker/login-action from 4.7.0 to 4.8.0 | upstream CI |
| `8941c6cb` | 2026-11-13 | conflict | chore(deps): bump actions/setup-python from 7.0.0 to 7.1.0 | upstream CI |
| `c56b5a49` | 2026-11-14 | clean | docs(rfc): add RFC 007 source revision publication for #2793 | upstream docs, changelog or site; the fork keeps its own |
| `4d108b52` | 2026-11-14 | conflict | docs(rfc): align RFC 007 containment step with the shipped slice | upstream docs, changelog or site; the fork keeps its own |
| `33b1455b` | 2026-11-16 | conflict | fix(antigravity): proxy sidecar to hub and lazy-load vectors (#3019) | an integration or benchmark we do not run |
| `05e15eba` | 2026-11-16 | conflict | fix(antigravity): expose real mcp_server module and preserve hub drawer sort/content | an integration or benchmark we do not run |
| `8dc627de` | 2026-11-19 | conflict | docs(changelog): re-mine journal and owner-scoped prunes | upstream docs, changelog or site; the fork keeps its own |
| `f974e1b9` | 2026-11-19 | conflict | test(antigravity): start Node once per module for hook-common probes | an integration or benchmark we do not run |
| `b8e2a81f` | 2026-11-19 | conflict | docs(changelog): backfill unreleased entries and fix the 3.12.0 date | upstream docs, changelog or site; the fork keeps its own |
| `3fe146f2` | 2026-11-20 | conflict | docs(deploy): drop the double hyphen from the plist header comment | upstream docs, changelog or site; the fork keeps its own |
| `d4a0bf80` | 2026-11-23 | conflict | fix(sqlite_exact): join parent-key lookups with UNION ALL | a backend production does not run (production is postgres + pgvector) |
| `252ba8e0` | 2026-11-24 | conflict | fix(repair): carry the journal and .mempalace into rebuilt palaces | chroma/SQLite palace repair and integrity; production is pgvector |
| `aae4d8aa` | 2026-10-07 | clean | fix(chroma): hide reserved chroma metadata in lexical search | a backend production does not run (production is postgres + pgvector) |
| `6628d5ea` | 2026-11-25 | conflict | fix(integrity): tighten the full-check cache and record semantics | chroma/SQLite palace repair and integrity; production is pgvector |
| `242a9cb4` | 2026-11-25 | conflict | fix(integrity): never report a check that could not run as corruption | chroma/SQLite palace repair and integrity; production is pgvector |
| `00dee45e` | 2026-11-25 | conflict | fix(integrity): preserve crash evidence and isolate FTS recovery | chroma/SQLite palace repair and integrity; production is pgvector |
| `71401b9d` | 2026-11-25 | conflict | docs(changelog): credit the rebuild journal carry and harden its tests | upstream docs |
| `43954067` | 2026-11-25 | conflict | test(repair): keep the symlinked state-dir rebuild test meaningful with write markers | chroma/SQLite palace repair and integrity; production is pgvector |
| `ea9853ad` | 2026-11-25 | conflict | fix(repair): release this process's Chroma handles before the in-place archive rename | chroma/SQLite palace repair and integrity; production is pgvector |
| `c49d3ea7` | 2026-11-30 | conflict | fix(hermes): kg_invalidate reports when no active fact matched (#3075) | an integration or benchmark we do not run |
| `11ebe17a` | 2026-12-01 | conflict | perf(sqlite_exact): stream the full vector load into a preallocated matrix (#3086) | a backend production does not run (production is postgres + pgvector) |
| `306c7ebe` | 2026-12-01 | conflict | fix(repair): carry peers.json into rebuilt palaces (#3071) | chroma/SQLite palace repair and integrity; production is pgvector |
| `977ff12d` | 2026-11-30 | clean | feat(devin): add MCP PreToolUse validation hook (#2261) | an integration or benchmark we do not run |
| `760245bf` | 2026-12-06 | conflict | feat(repair): add --mode fts-rebuild to rebuild only the FTS5 index (#3113) | chroma/SQLite palace repair and integrity; production is pgvector |
| `cfb15690` | 2026-12-06 | conflict | fix(chroma): refuse writes when an HNSW segment runs away or the disk is nearly full (#3112) | a backend production does not run (production is postgres + pgvector) |
| `9e8517b7` | 2026-12-06 | conflict | fix(chroma): report the index as diverged when quarantine loses vectors (#3109) | a backend production does not run (production is postgres + pgvector) |
| `7410cc05` | 2026-12-06 | clean | fix(repair): retry a readonly quick_check refusal on a writable connection (#2628) | chroma/SQLite palace repair and integrity; production is pgvector |
| `23fcdc80` | 2026-12-06 | conflict | fix: baseline HNSW staleness against each segment's own last write (#2891) | a backend production does not run (production is postgres + pgvector) |
| `91093eb5` | 2026-12-06 | conflict | fix(repair): add offline SQLite header salvage (#2735) | chroma/SQLite palace repair and integrity; production is pgvector |
| `b7f78f8d` | 2026-12-09 | conflict | perf(search): match a small collection from its own text, not the shared FTS table (#3145) | chroma_sqlite only (a small collection read from its own text): a backend production does not run |
| `5eb0ea95` | 2026-12-09 | conflict | fix(cursor): keep the workspace off sys.path in every hook interpreter (#3147) | an integration or benchmark we do not run |
| `8888a8fe` | 2026-12-10 | conflict | docs: point benchmark reproduction note to BENCHMARKS.md (#1549) | upstream docs, changelog or site; the fork keeps its own |
| `096b1d34` | 2026-12-10 | clean | docs: fix recovery search commands (#2077) | upstream docs, changelog or site; the fork keeps its own |
| `318b1987` | 2026-12-10 | conflict | docs(mcp): explain SSH and Docker stdio lifecycle (#3098) | upstream docs, changelog or site; the fork keeps its own |
| `86abf299` | 2026-12-10 | clean | docs: add software engineering memory example (#285) | upstream docs, changelog or site; the fork keeps its own |
| `2f22a042` | 2026-12-10 | conflict | docs(changelog): fill in Unreleased ahead of 3.13.0 (#3144) | upstream docs, changelog or site; the fork keeps its own |
| `56b58fc4` | 2026-12-13 | clean | docs(cursor): fix the commands in the MCP PATH troubleshooting step (#3106) | upstream docs, changelog or site; the fork keeps its own |
| `3af31a23` | 2026-12-13 | conflict | fix(chroma): reject impossible HNSW metadata memo indexes (#3160) | chroma backend (HNSW metadata memo guard): as 14b777c2 |
| `e3b10bf0` | 2026-12-13 | clean | fix(benchmarks): keep the ranking when the rerank reply is cut off (#3107) | an integration or benchmark we do not run |
| `bc9f2c4f` | 2026-12-14 | conflict | fix(chroma_sqlite): match Python whitespace trimming in not_bookkeeping_sql | a backend production does not run (production is postgres + pgvector) |
| `14b777c2` | 2026-12-14 | conflict | fix(chroma): preserve transient EOFError/OSError in _SafePersistentDataUnpickler.load | chroma backend (pickle safety in the HNSW metadata loader): production is pgvector; port first if a chroma palace ever returns |
| `68413bbb` | 2026-12-14 | conflict | fix(chroma): validate and unpickle the same immutable bytes buffer | chroma backend (pickle safety): as 14b777c2 |

## Status of the picks

| topic | PR | merged | what |
|---|---|---|---|
| 1 S privacy | | | ef181901, 5e48deee |
| 2 D data loss | | | 63b4053e, 57e3c31e, 83cb12ac |
| 3 P pgvector, E embedding | | | ef7e77ad, 23649140 |
| 4 H hooks | | | cd91fc3a, 195d5716, 02e2a789 |
| 5 M miners | | | 4e82b1ef, edbca203 |
| 6 Q search, K kg | | | eb36043a, ce1e2db1, 898e7332, a3cf8f6a |
| S2, S3 security ports | | | 951b14bf + 1dc2ce4a; 96169415 + 8dd706ab (by 2026-12-18) |
