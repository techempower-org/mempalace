# Backends

What feeds the production palace and what it runs on, tiered by status.
`~/.claude/scripts/backends-report.sh` reads this file for the daily brief
(the "Backends grow continually" rule, 2026-10-27): add one adapter per
idle slot, then add or move its row here in the same PR.

Each adapter timer's unit retries a failed run every 10 minutes, at most six
times in four hours: a run fails when another mine holds the palace lock,
which is how the Slack run of 2026-10-28 08:34 was lost. Every write redacts
credential-shaped text first (#596).

Every status below was measured on the palace host on 2026-10-27, read-only
against the live palace (1,261,277 drawers): drawer counts come from
`metadata->>'source_file'` and model names from the running daemon's
environment. A service's name in a drawer path is not ingest: every
Slack, Gmail, Notion, Outline and Home Assistant match on 2026-10-27 was
a memory file or transcript *about* the service. Re-measure before
moving a row. A row marked *not measured*
is inferred from code, not from the palace. The ingest rows sum to
1,258,695; the other 2,582 drawers are tests and one-offs
(`flush-trigger` 1,500, an NFS backup tree 686, `~/.config/claude-code`
118, hand-named sessions).

Tiers:

- **live**: drawers arrive without anyone running a command.
- **supported**: an adapter or normalizer exists; nothing in production
  uses it.
- **missing**: data exists somewhere JP owns, the palace has none of it,
  and there is no adapter.
- **candidate**: proposed, not yet scoped.

## Ingest sources

| Source | Tier | Drawers (2026-10-27) | Path in | Needs | Token | Token-less by |
|---|---|---|---|---|---|---|
| Claude Code transcripts | live | 1,026,748 (`.jsonl`) + 60,866 other session files (tool results, scratch) | `~/.claude/projects/` synced 3-way by Syncthing (older drawers carry the disks path `/mnt/raid/claude-config/projects/`); Stop/PreCompact hooks mine them | — | none | — |
| Project files | live | 65,022 | `~/Projects/**` via `mempalace mine --mode projects` (older drawers carry the disks path `/mnt/raid/projects/`) | — | none | — |
| CLAUDE.md and `docs/*.md` | live | 29,939 | `palace-memory-sync.sh` PostToolUse hook on edits | #528: `docs/specs/` held 0 drawers on 2026-09-18 | none | — |
| Auto-memory (`~/.claude/projects/*/memory/`) | live | 8,898 | mined with the project dirs | #421: first-class curated drawers | none | — |
| Diary and hook saves | live | 67,222 (no `source_file`) | `tool_diary_write` (silent hook save) | — | none | — |
| Codex CLI, Gemini CLI, Aider, OpenCode, Warp sessions | supported | not measured | `mempalace/sources/` adapters, `normalize.py` | a mine target on a host that runs those tools | none | — |
| ChatGPT and claude.ai exports, Slack export JSON, Continue | supported | not measured | `normalize.py` parsers | an export file to mine | none | — |
| livekit-voice phone calls | live (private) | 411 in `mempalace_private_drawers`, 0 in the drawers collection (121 of 139 records have a transcript) | hourly user timer `palace-calls-mine.timer` on the palace host: `mempalace mine ~/.local/share/livekit-voice/calls --source livekit-calls`; privacy class `sensitive` | — (session transcripts that quote a call are now filed privately too: #588, #590, #591) | none | — |
| Slack (The Homefront) | live (2026-10-27) | 560: #events 108 / 84 days, #yurt 420 / 263 days (wing `homefront`), the morning brief 32 / 15 days (wing `plan_realm_watch`; self-DM, the 15 briefs only); 0 private | `palace-slack-mine.timer` daily 08:30 on the palace host: `mempalace mine … --source slack`; channels under `slack_sources` in the palace config; token in `~/.config/palace-slack/env` (0600, from the vault item `slack-te-user-token`) | other channels as asked; re-copy the token if it is rotated | agent vault | — |
| Gmail | missing | 0 | none | Takeout mbox mined locally, or an API adapter | unclear | — |
| Notion | missing | 0 | none | export adapter | unclear | — |
| Outline (self-hosted) | live (2026-10-28) | 7,471 drawers from 328 published documents in 8 collections (wing `outline_wiki`), 0 sensitive (first run 2026-10-28; the daily timer runs from 2026-10-29) | `palace-outline-mine.timer` daily on the palace host: `mempalace mine … --source outline`; `outline_url` in the palace config; token in `~/.config/palace-outline/env` (0600, from the vault) | re-copy the token if it is rotated | agent vault | — |
| Home Assistant logs | missing | 0 | none | logbook/recorder export adapter | unclear | — |
| Google Voice SMS (arrives as Gmail) | candidate | 0 | — | rides on the Gmail adapter | unclear | — |
| Calendar | candidate | 0 | — | ICS export adapter | unclear | — |
| Browser history on the desktop | candidate | 0 | — | JP's call (privacy) before any work | unclear | — |
| YouTube transcripts of the show | candidate | 0 | — | caption download plus a transcript normalizer | unclear | — |

## Model and storage backends

| Backend | Tier | Role | Needs | Token | Token-less by |
|---|---|---|---|---|---|
| all-MiniLM-L6-v2 (ONNX, local, 384-dim) | live | drawer and query embeddings; no `MEMPALACE_EMBEDDING_MODEL` override is set | — | none | — |
| embeddinggemma, embeddinggemma2, adaptmem_ft, openai-compat (`embedding.py`) | supported | alternative embedders | a switch is a full re-embed; #386 and #468 (no embedder identity recorded) first | unclear | — |
| flashrank `ms-marco-TinyBERT-L-2-v2` | live | palace-daemon rerank (`PALACE_RERANK_ENABLED=true`) | — | none | — |
| PostgreSQL + pgvector (HNSW) | live | drawer store, BM25 (`doc_tsv`), trigram, `source_file` index (#567) | — | unclear | — |
| Apache AGE | live (store) | knowledge graph (`MEMPALACE_KG_BACKEND=age`) | AGE ≥ 1.8 for a fast KG write-through, with a btree on each vertex label's `id` ([#607](operators/2026-12-29-age-vertex-id-indexes.md)) | unclear | — |
| KG write-through and LLM triple extraction | supported, off | `MEMPALACE_KG_WRITETHROUGH=0`, `MEMPALACE_KG_EXTRACTION_QUEUE=0` | #379 (re-enable after the extractor redo) | unclear | — |

Not palace backends, though they are sometimes listed as such: nomic embed
via ollama-embed (no palace code path uses it), NVIDIA Nemotron (the
`palace-nemotron` contest project), and Azure AI Foundry (`xreview`, the
cross-model review).

## Evaluated

Candidates read or tried and not (yet) adopted. One row each, with where the evaluation lives.

| Candidate | Kind | Status | Why, and what transfers | Token | Token-less by |
|---|---|---|---|---|---|
| Memorilla (Stanford, arXiv 2610.21375; Apache-2.0) | recall model: a 194M memory module that reads a document store with the query and writes 16 latent tokens into a frozen Qwen3-8B | evaluated 2026-11-16, not adopted | Latent tokens cannot reach hosted models; the output is a lossy derivative; it is tied to one model pair; inference needs a ≥32 GB bf16 card. What transfers: query-dependent *selection* of verbatim text before injection, and its personal-memory benchmarks for measuring recall. A three-stage experiment (public data first; drawers only on a local card) is in [the read](research/2026-11-16-memorilla-read.md). | unclear | — |
| Nysa (usenysa.com) | hosted shared memory for agents via MCP; joins meetings; per-department API keys (a cold vendor pitch, 2026-10-30) | evaluated 2026-11-01 (JP "evaluate"), NOT adopted | Company memory leaves the LAN (our drawers carry benefits, health and personal data) and the vendor reads meetings. The palace already covers search and write through MCP and hooks. Revisit only if a partner org needs a shared brain we do not host. | paid SaaS account | — |
