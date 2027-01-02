# MemPalace (techempower-org fork)

**TechEmpower's production fork of [MemPalace/mempalace](https://github.com/MemPalace/mempalace)** (transferred from `jphein/mempalace` in May 2026)

> [!CAUTION]
> # 🚨 CRITICAL SECURITY WARNING: BEWARE OF SCAMS (upstream notice)
> **MemPalace has NO other official websites.**
>
> The **ONLY** official sources are:
> 1. The upstream **[GitHub repository](https://github.com/MemPalace/mempalace)** and this fork's **[GitHub repository](https://github.com/techempower-org/mempalace)**
> 2. The **[PyPI package](https://pypi.org/project/mempalace/)**
> 3. The docs at **[mempalaceofficial.com](https://mempalaceofficial.com)**
>
> **ANY other domain** (including `.tech`, `.net`, or other `.com` variants) is an **impostor** and may distribute **malware**. Do not download executables from untrusted sites. Details and timeline: [docs/HISTORY.md](docs/HISTORY.md).

> [!IMPORTANT]
> **🚨 Claude Code sessions expire in 30 days w/out auto-save hooks wired!** **[Read this →](https://github.com/MemPalace/mempalace/discussions/1388)**
>
> Need the shortest recovery/setup path? Use the
> [Claude Code retention setup checklist](https://mempalaceofficial.com/guide/claude-code-retention.html).

[![version-shield][version-shield]](https://github.com/techempower-org/mempalace/releases) [![upstream-shield](https://img.shields.io/badge/upstream-3.11.0-7dd8f8?style=flat-square&labelColor=0a0e14)](https://github.com/MemPalace/mempalace/releases)
[![python-shield](https://img.shields.io/badge/python-3.10+-7dd8f8?style=flat-square&labelColor=0a0e14&logo=python&logoColor=7dd8f8)](https://www.python.org/)
[![license-shield](https://img.shields.io/badge/license-MIT-b0e8ff?style=flat-square&labelColor=0a0e14)](LICENSE)

---

## What this is

A verbatim-first local AI memory system. This fork tracks `upstream/develop` through the post-v3.9.0 sync (2026-09-01, commit `e8098348`) and runs in production on a **618K+ drawer Postgres + pgvector + Apache AGE palace** behind [palace-daemon](https://github.com/techempower-org/palace-daemon). It carries fork-ahead commits that compose with — not replace — bensig's release direction; the v3.3.5 release (2026-05-10) includes our co-authored `_get_collection` retry-once via upstream #1377. The full suite passes on `main` (`pytest --collect-only -q` for the current count).

The fork's architectural thinking — the four-layer memory model, the [verbatim-vs-derivative thesis](docs/research/verbatim-vs-derivative-axis.md), design principles, and the two-memory-layer pairing with Auto Dream — lives in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). The new things here are *what we've learned*, not just what we've fixed.

## Why this fork exists

We surveyed the memory-system landscape in April 2026 and found no verbatim-first local system with MCP. The landscape has since fragmented — MCP memory servers proliferated in May 2026 — but the [verbatim-vs-derivative axis](docs/research/verbatim-vs-derivative-axis.md) remains the clearest architectural dividing line. Updated survey as of 2026-05-24:

### Verbatim-first systems

| System | Local? | MCP? | First public | Notes |
|---|---|---|---|---|
| **MemPalace** ([upstream](https://github.com/MemPalace/mempalace)) / **[techempower-org fork](https://github.com/techempower-org/mempalace)** | Yes | Yes | 2026-04-06 (v3.0.0) | What we have. 409K+ drawers in production. Postgres + pgvector + AGE knowledge graph + BM25/vector/graph hybrid search. ~53K stars (upstream, 2026-05-28). |
| [Longhand](https://github.com/Wynelson94/longhand) | Yes | Yes, 17 tools | 2026-04-14 (v0.9.1) | Closest cousin. Claude Code-specific — indexes `~/.claude/projects/*.jsonl` verbatim. SQLite + ChromaDB. Deterministic file-state replay via stored diffs. |
| [Celiums](https://celiums.ai/) | Yes (SQLite, Docker, or DO) | Yes, 6 tools | 2026-04-08 | Full module text with PAD emotional vectors, importance scores, circadian metadata. 500K+ expert-module knowledge base alongside personal memory. |
| [mcp-memory-service](https://github.com/doobidoo/mcp-memory-service) | Yes (SQLite) or Cloudflare Workers | Yes | 2024-12-26 | The long-standing verbatim option (v10.36.6). Turn-level storage; MiniLM local embeddings. REST API + MCP + OAuth + CLI + dashboard. |
| [iai-mcp](https://github.com/CodeAbra/iai-mcp) | Yes (LanceDB) | Yes | ~2026 | Three-layer: episodic (verbatim, write-once), semantic (consolidated summaries), procedural (stable preferences). Background sleep-cycle consolidation. |
| [ai-memory](https://github.com/alphaonedev/ai-memory-mcp) | Yes (SQLite FTS5) | Yes, 43 tools | ~2026 | Rust binary. Three tiers with configurable TTL. Autonomous curator daemon (auto-tag, contradiction detection, dedup). Ed25519 attestation. |
| [Open Brain (OB1)](https://github.com/NateBJones-Projects/OB1) | Yes (Postgres + pgvector, Docker) | Yes, 10 tools | ~2026 | Separates raw data from embedding indexes — rebuild indexes without touching source. HNSW sub-ms vector search. |

### Extraction-based / derivative systems

| System | Local? | MCP? | First public | Notes |
|---|---|---|---|---|
| [claude-mem](https://github.com/thedotmack/claude-mem) | Yes (SQLite + ChromaDB) | Yes | ~2025-10 | **89K+ stars** — largest community by far. AI-compressed summaries, not verbatim. "Endless Mode" for extended sessions. |
| [Mem0](https://github.com/mem0ai/mem0) / [OpenMemory](https://github.com/mem0ai/openmemory) | Partial | Yes | 2023-06 | ~48K stars. New 2026 algorithm: single-pass hierarchical extraction + multi-signal retrieval (91.6% accuracy). Opt-in `infer=False` for verbatim hard constraints. Graph Memory locked behind Pro. |
| [Zep / Graphiti](https://github.com/getzep/graphiti) | Partial (Neo4j/FalkorDB) | Yes (Graphiti MCP v1.0) | 2023 / 2024 | ~22.8K stars. Temporal knowledge graph with dual timelines. 63.8% LongMemEval. Cloud Pro $99/mo+. |
| [Letta](https://github.com/letta-ai/letta) (formerly MemGPT) | Yes | Partial (transitioning) | 2023-10 | ~22.8K stars. V1 architecture rework (Mar 2026) — heartbeats deprecated. New [Letta Code](https://github.com/letta-ai/letta-code) (memory-first coding agent). Three-tier: core/recall/archival. MCP shifting from server-side to client-side skills. |
| [Supermemory](https://github.com/supermemoryai/supermemory) | Cloud-first (Cloudflare Workers) | Yes | ~2024 | 22.7K stars. Fact extraction + graph. Dual-layer timestamps. Plugins for Claude Code, OpenCode, Hermes. |
| [Cognee](https://github.com/topoteretes/cognee) | Yes | Yes | 2023-08 | ~14.8K stars. "Memory control plane" via ECL pipeline. MCP with graph/RAG/code/cypher search modes. v1.1.0.dev1. |
| [Hindsight](https://github.com/vectorize-io/hindsight) | Yes (Docker) | Yes | 2026-01-05 | ~14K stars. v0.6.2. Three ops: retain/recall/reflect. Bank Template Hub, Constellation graph view. Fortune 500 production use. |
| [CaviraOSS OpenMemory](https://github.com/CaviraOSS/OpenMemory) | Yes | Yes | 2025-10-26 | 4.1K stars. TypeScript. Time-based filtering, connectors for GitHub/Notion/GDrive. Migration tools from Mem0/Zep/Supermemory. |

### Structured / hybrid approaches

| System | Local? | MCP? | First public | Notes |
|---|---|---|---|---|
| [agentmemory](https://github.com/rohitg00/agentmemory) | Yes (SQLite) | Yes, 53 tools | ~2026-04 | 9.4K stars. BM25 + vectors + KG via RRF. Confidence decay, auto-archival. 95.2% R@5 on LongMemEval-S. |
| [EngramX](https://github.com/NickCirv/engram) | Yes (SQLite) | Yes | 2026-04-11 | v4.0 "Skill Pack" (May 2026). Context spine intercepts file reads — ~89% token reduction. 8 IDEs. Bi-temporal mistake prevention. 3-layer cache (23us/op). |
| [EverOS / EverMind](https://github.com/EverMind-AI/EverOS) | Yes (Docker) | Yes | ~2025 | SOTA on LoCoMo (93.05%), LongMemEval-S (83.0%). Three-phase lifecycle: episodic → semantic → reconstructive. Multimodal. |
| [OMEGA](https://github.com/omega-memory/core) | Yes (SQLite + ONNX) | Yes, 25 tools | ~2026-03 | 95.4% LongMemEval. Zero external deps. AES-256-GCM encryption at rest. Open-core (Apache 2.0 core; Pro for multi-agent). |

### Academic / not-yet-shipped

| System | Notes |
|---|---|
| [True Memory](https://arxiv.org/abs/2605.04897) | arXiv 2026-05. Six-layer verbatim-first architecture. 93.0% LoCoMo, 87.8% LongMemEval, 76.6% BEAM-1M. Argues "extraction at ingestion is the wrong primitive" — independent validation of the verbatim thesis. No code release yet. |

### Notable shifts since April 2026

- **The verbatim thesis has academic validation.** True Memory (arXiv:2605.04897) independently argues that extraction at ingestion is the wrong primitive, scoring 93.0% on LoCoMo vs Mem0's 61.4%. New entrants iai-mcp and ai-memory both chose verbatim-first designs, suggesting the pattern has reached broader adoption.
- **claude-mem (89K+ stars) is the elephant in the room.** Explicitly non-verbatim (AI compression), but its community size makes it the default comparison point. The largest system taking the opposite architectural approach.
- **Letta V1 rework (Mar 2026) deprecates heartbeats and server-side MCP.** MCP support is shifting to client-side skills; the story is less clear-cut than before.
- **Mem0 shipped a significant algorithm upgrade** (single-pass hierarchical extraction + multi-signal retrieval → 91.6%) without going verbatim. Added opt-in `infer=False` for verbatim hard constraints — an escape hatch, not a core commitment.
- **MCP memory server space fragmented dramatically.** At least 6 new systems with MCP support since April: agentmemory, OMEGA, ai-memory, iai-mcp, Open Brain, EngramX v4.0. Most are local-first SQLite. Differentiators narrowing to verbatim-vs-extraction and consolidation strategy.

The April-2026 verbatim cluster (MemPalace, Celiums, Longhand, engram all within ~8 days) is no longer an isolated coincidence — it was the leading edge of a pattern now confirmed by academic work and a second wave of implementations. The differentiator: **verbatim storage is the foundation; everything else (tags, KG, decay, summaries, consolidated indices) is enrichment layered on top.**

## Quickstart

```bash
git clone https://github.com/techempower-org/mempalace.git
cd mempalace
uv sync --extra dev          # recommended; or: python -m venv venv && pip install -e ".[dev]"

uv run mempalace init ~/Projects --yes
uv run mempalace mine ~/Projects/myproject
uv run mempalace search "why did we switch to GraphQL"
uv run mempalace audit                     # score how well organized the palace is (read-only)
```

### MCP bridge on PATH

One step the install above does not cover, and the one that breaks most often. The
plugin manifests (`.claude-plugin/plugin.json`, `.mcp.json`, `mcp.json`,
`.cursor-plugin/mcp.json`, `.antigravity-plugin/mcp_config.json`) declare the MCP server
as the **bare command** `mempalace-mcp`, so that console script has to resolve on the
PATH *the editor was launched with*. A GUI-launched editor does not inherit the shell
PATH that has your project venv active, so a working `uv run mempalace` and a working
MCP bridge are two different questions.

```bash
ln -s "$PWD/.venv/bin/mempalace-mcp" ~/.local/bin/mempalace-mcp   # or anywhere already on PATH
mempalace doctor
```

`mempalace doctor`'s first check is `shutil.which("mempalace-mcp")` and reports at error
level when it misses, so it answers this directly.

For a daemon-fronted install, point the symlink at palace-daemon's wrapper instead — it
sources `PALACE_DAEMON_URL` / `PALACE_API_KEY` from `~/.config/palace-daemon/env` and
`exec`s the bridge, which keeps the API key out of both your shell rc and the editor's
config file:

```bash
ln -s ~/Projects/palace-daemon/clients/mempalace-mcp-wrapper.sh ~/.local/bin/mempalace-mcp
```

Skip it and every session fails with `Executable not found in $PATH: mempalace-mcp`.
That failure is quiet: the search tool is rarely called directly, so nothing surfaces it
until someone asks the palace a question and gets nothing — it went unnoticed
fleet-wide for days in #425.

52 MCP tools cover palace reads/writes, knowledge-graph operations,
cross-wing navigation, drawer management, agent diaries, and agent
coordination (logstream events + artifact handoffs). Installation
and the full tool list:
[mempalaceofficial.com/reference/mcp-tools](https://mempalaceofficial.com/reference/mcp-tools.html).

For a daemon-fronted deployment (recommended once palace size reaches the multi-thousand-drawer range), see [palace-daemon](https://github.com/techempower-org/palace-daemon)'s setup. The fork's `scripts/deploy.sh` is a one-command Syncthing-aware redeploy: push fork main, restart palace-daemon, post-restart import-check that the new fork-ahead surface is loaded.

## What it looks like in production

A Stop hook fires every 15 messages in Claude Code, triggers verbatim transcript mining via the daemon's `/mine` endpoint (no LLM in the loop), and renders a terminal line so the user sees the ingest land:

```json
{"systemMessage": "✦ Transcript ingest triggered (wing=wing_realmwatch)"}
```

`search_memories` (via `mempalace_search` MCP tool) returns results with scope-authoritative context so callers can tell when the vector layer underdelivered:

```json
{
  "query": "kiyo xhci usb crash fix razer",
  "total_before_filter": 15,
  "available_in_scope": 160351,
  "warnings": [],
  "results": [
    {"drawer_id": "drawer_kiyo-xhci-fix_technical_a8b2c4...", "wing": "projects",
     "room": "technical", "similarity": 0.859, "matched_via": "drawer", ...},
    {"drawer_id": "drawer_kiyo-xhci-fix_technical_d5e7f9...", "wing": "kiyo-xhci-fix",
     "room": "technical", "similarity": 0.852, "matched_via": "drawer", ...}
  ]
}
```

When the HNSW index is genuinely degraded (rare, post-fix), the same call returns `warnings: ["vector search returned 0 of 5 requested; filled 5 from sqlite+BM25 keyword match"]` with hits tagged `"matched_via": "sqlite_bm25_fallback"` — data is never silently hidden.

## Current state

**Substrate (2026-05-15).** Postgres + pgvector + Apache AGE shipped on `main` and serving production traffic. PG16 + pgvector 0.8.2 + AGE 1.6.0 on `<db-host>:5433`. One engine consolidates vector search, full-text search (tsvector BM25), graph traversal, and the temporal entity-relationship store — previously four separate systems (ChromaDB + SQLite + graph cache). 8/9 bench suites pass. Full operator narrative at [`docs/operators/pgvector-cutover-runbook.md`](docs/operators/pgvector-cutover-runbook.md).

**AGE integration (2026-05-22).** [PR #101](https://github.com/techempower-org/mempalace/pull/101) merged — six-phase AGE integration complete. Writethrough middleware on every drawer write extracts entities and creates `:MENTIONS` edges in the AGE graph. Backfill running against 335K+ existing drawers at ~5/s. The `mempalace_walk_palace` MCP tool enables Cypher traversal by wing, room, or entity. A [2026-05-17 spike](https://github.com/techempower-org/multipass-structural-memory-eval/blob/feat/rlm-adapter/docs/benchmarks/2026-05-17-age-write-through-spike.md) showed graph signal adds **+9pp R@5** over vector-only retrieval.

**Hybrid retrieval (2026-05-24).** `candidate_strategy="hybrid"` (vector ∪ tsvector BM25 ∪ AGE graph-expanded candidates, hybrid-reranked) is now the MCP default for all callers.

## What this fork ships

Three bands of work, all instances of the [architectural principles](docs/ARCHITECTURE.md#design-principles). Detail rows in the [fork change inventory](#fork-change-inventory) and [`FORK_CHANGELOG.md`](FORK_CHANGELOG.md).

- **Structural retrieval fixes.** Verbatim-only model: hooks no longer write 1KB checkpoint summaries; auto-mined transcript chunks land in `mempalace_drawers` and `mempalace_search` reaches them directly. One collection, one search path, no kind-filter / over-fetch hack.
- **Single-writer architecture.** [palace-daemon](https://github.com/techempower-org/palace-daemon) is the only process that opens the palace; clients connect over HTTP. ChromaDB HNSW concurrency hazards become structurally impossible.
- **Deterministic hook saves.** Silent saves bypass auto-memory conflicts — the LLM is no longer in the save path. Verbatim transcript ingest is the entire save path.

## How the fork diverges today

The complete current-state map of code divergence from `upstream/develop` (as of the 2026-07-02 sync; ~30 fork-only modules, 88 modified files). Chronological detail per change lives in [`FORK_CHANGELOG.md`](FORK_CHANGELOG.md); this is the by-area view.

| Area | What the fork adds/changes | Status vs upstream |
|---|---|---|
| **Auto-query context injection** | `mempalace/auto_query/` — UserPromptSubmit hook pipeline (shell pre-filter → signal scoring → router → search → injection), periodic depth refresh, lowercase wing/alias matching, decision log, TTL depth cache | Fork-only |
| **Tags** | `tags.py` + `tag_extraction.py` (TF-IDF auto-extraction on write), `$contains_all`/`$contains_any` filters across chroma + postgres backends, tag surfaces in MCP tools | Fork-only |
| **Postgres production backend** | `backends/postgres.py` (RFC 001, psycopg3, production at 411K drawers), `migrate_to_postgres.py`, install/cutover scripts, postgres fast paths in `tool_status` | Fork-only; upstream ships a parallel `backends/pgvector.py` — consolidation candidate |
| **Knowledge graph on Apache AGE** | `knowledge_graph_age.py`, `palace_graph_age.py`, `backfill_age.py`, LLM triple-extraction pipeline (`kg_llm_extractor.py`, `kg_triple_worker.py`, write-through, canonical vocab + predicate normalization), systemd worker units | Fork-only; composes with upstream #1895 graph auto-population; upstream PR #1903 (`BaseKGStore`) would give it a proper plug point |
| **Retrieval quality stack** | `rrf.py` (opt-in RRF fusion; convex default won our labeled A/B), `multi_encoder.py`, `cross_encoder_rerank.py`, `calibration.py` (isotonic scaffolding), `recency.py` (decay weighting), BM25 top-up warnings | Fork-only; rerank/calibration pending a labeled conversational probe set |
| **Ingest & write quality** | `write_sanitizer.py`, `novelty.py` + wiring (novelty tagging on mine), `room_taxonomy.py` (canonical 7-room taxonomy + validation), `pending_queue.py`, verbatim mode (`hooks.verbatim_mode`), miner `--workers` parallel-prepare | Fork-only |
| **Source adapters (RFC 002)** | `sources/` adapter contract + concrete adapters: opencode, aider, codex, gemini, warp, conversations, filesystem | RFC 002 + OpenCode adapter PR'd upstream ([#1484](https://github.com/MemPalace/mempalace/pull/1484) open); upstream detects session formats in `normalize.py` instead — architectural conversation |
| **Feedback & ratings** | `ratings.py` + `mempalace_rate_memory` MCP tool (bounded rating signal into ranking) | Fork-only |
| **Embedding** | `adaptmem_ft` SentenceTransformer encoder option, ORT intra-op thread cap + lazy-download fix for the capped session | Fork-only (thread-cap issue upstream #1068) |
| **Daemon routing** | `auto_wake.py` (WoL for a sleeping palace host), `PALACE_DAEMON_URL` strict routing in CLI/hooks/MCP with startup announce, daemon-strict skip of local probes | Fork-specific (assumes [palace-daemon](https://github.com/techempower-org/palace-daemon)); portable pieces could upstream |
| **Hooks** | Silent deterministic saves (`hook_silent_save`), PostCompact + SessionStart compact-recovery wiring, ms-scale timeouts, `hooks/palace-auto-query.sh` | Fork-only; upstream moved toward non-blocking saves in v3.3.0 — direction already aligned |
| **Docs/CI machinery** | `docs/fork-changes/` + renderers, `check-docs.sh` drift gate, lint-docs workflow, ARCHITECTURE/ECOSYSTEM/BIBLIOGRAPHY, benchmark corpora + eval scripts (fusion A/B, rerank, chunk ablation) | Fork-specific (eval scripts upstreamable) |

Not divergence: everything else — the fork tracks upstream verbatim and re-syncs regularly (last: 213 commits, [#369](https://github.com/techempower-org/mempalace/pull/369)).

## Planned work

Organized around the [verbatim-vs-derivative axis](docs/ARCHITECTURE.md#1-verbatim-vs-derivative-is-the-canonical-axis). Each item evaluated against the architectural principles.

| ID | What | Status | Tracking |
|---|---|---|---|
| P0 | Multi-label tags (3-8 per drawer, TF-IDF extraction) | **Shipped** (auto-extract on write + length/count caps) | Fork-side; see [`FORK_CHANGELOG.md`](FORK_CHANGELOG.md) |
| P1 | Derive hierarchy from unambiguous signals (cwd, transcript path) | Open | Fork-side |
| P2 | Decay / recency weighting (Weibull) | **Shipped** (recency-decay search weighting + `prune --stale-days`) | Fork-side; rerank also tracked upstream |
| P3 | Feedback loops (rerank + rating MCP tool) | **Shipped** (`mempalace_rate_memory` + bounded rating signal); rerank tracked upstream | Fork-side; see [`FORK_CHANGELOG.md`](FORK_CHANGELOG.md) |
| P4 | KG auto-population + entity resolution | **Shipped 2026-05-22** | [PR #101](https://github.com/techempower-org/mempalace/pull/101) |
| P5 | Temporal fact validity (SPOC context slot) | Open, depends on P4 | — |
| P6 | Input sanitization on writes | Low priority while local-only | — |
| P7 | Alternative storage modes | **Shipped** (pgvector+AGE) | [RFC 001 #743](https://github.com/MemPalace/mempalace/pull/743) |
| P8 | Corpus partitioning by purpose | On hold | [Design doc](docs/designs/multi-palace-separation.md) |

## Active investigations

- **End-to-end QA measurement on the post-structural-fix palace** — the "17% E2E QA" attribution to engram-2 in earlier drafts was [not substantiated in their published materials](docs/research/2026-05-24-memory-system-benchmarks.md#the-engram-2-17-e2e-qa-for-mempalace-claim); the corpus-shape pathology it surfaced (checkpoint domination of `mempalace_search` results, pre-migration `kind=content` returning 3 tokens/Q vs post-migration 1,267) is real and is closed. **Results published** in [`notebook/data/cat9-postmigrate-e2e/REPORT.md`](notebook/data/cat9-postmigrate-e2e/REPORT.md): on LongMemEval oracle (n=500, reader `o4-mini` / judge `gpt-5.3-chat`), the default `/search` path scores **97.0% R@5** and **60.40% E2E QA** — a +38.4pp retrieval→answer gap that locates the open work in consumption, not retrieval. (age-fused 17.60% is a known-broken-harness reading — snippet-width starvation + empty triples layer — not a verdict on graph fusion.)
- **Cat 9 / The Handshake** — generalizable measurement of the retrieval→consumption gap. 46.67% / 78.33% on RLM-vs-Familiar. Scaling across the verbatim-first cohort via [`jphein/multipass-structural-memory-eval`](https://github.com/jphein/multipass-structural-memory-eval).
- **Multi-palace separation** — curated "authority" vs auto-mined memory ([upstream #1018](https://github.com/MemPalace/mempalace/discussions/1018)). P8 may absorb. [Design doc](docs/designs/multi-palace-separation.md).

## Composition with upstream

A meaningful shift in 2026-04 and 2026-05: this fork increasingly *composes with* upstream rather than carrying parallel implementations.

- **Cherry-picks (in-flight upstream PRs we use early):** [#665](https://github.com/MemPalace/mempalace/pull/665) PostgreSQL backend (commit `5e90c72`, the substrate work above), [#1085](https://github.com/MemPalace/mempalace/pull/1085) batched inserts (`6be6fff` — CLOSED 2026-05-16, superseded by merged [#1185](https://github.com/MemPalace/mempalace/pull/1185); safe to drop on next sync), [#1087 rewrite](https://github.com/MemPalace/mempalace/pull/1087) `cmd_purge` via `delete(where=)` (`366a9ad`), [#1094](https://github.com/MemPalace/mempalace/pull/1094) None-metadata coercion (`43d728d`).
- **Co-authored merges:** [#1377](https://github.com/MemPalace/mempalace/pull/1377) (surgical `_get_collection` retry-once, shipped in v3.3.5 — originated from this fork via #1286 which igorls closed and re-extracted with `Co-authored-by` credit).
- **Coordinated reviews:** [#1199](https://github.com/MemPalace/mempalace/pull/1199) (rmdes' unbounded-ingest fix), [#1219](https://github.com/MemPalace/mempalace/pull/1219) (pepo72's drawer_id), [RFC 001 #743](https://github.com/MemPalace/mempalace/pull/743) (storage backend spec).
- **Closed in favor of upstream:** [#1171](https://github.com/MemPalace/mempalace/pull/1171) cross-process write lock (closed 2026-04-25 — Felipe's [#976](https://github.com/MemPalace/mempalace/pull/976) plus daemon-strict architecture obsoleted ours).

The fork ships structural moves first, validates them on the canonical palace, then either contributes upstream as PRs or aligns with upstream's parallel implementation. The composition is the point.

## Ecosystem

Four peer builds converged on the same architectural agreements as this fork (verbatim base layer, no LLM in index path, wings as scope routing, consumption problem unsolved by retrieval): [Familiar](https://github.com/jphein/familiar.realm.watch) (78.33% recall), [CampaignGenerator](https://github.com/kostadis/CampaignGenerator) (19.82x cost reduction), [Kent](https://github.com/kenchambers/kent) (APO training), [adaptmem](https://github.com/nakata-app/adaptmem) (orthogonal encoder lift). The [multipass-structural-memory-eval](https://github.com/M0nkeyFl0wer/multipass-structural-memory-eval) framework provides the Cat 9 / Handshake diagnostic.

Full inventory of companion tools, evaluation frameworks, competing systems, peer builds, and active forks in [`docs/ECOSYSTEM.md`](docs/ECOSYSTEM.md).

## Open upstream PRs

Open from this fork as of 2026-05-24. Run `gh pr list --repo MemPalace/mempalace --author jphein --state open` for the live list. Recently merged: [#1142](https://github.com/MemPalace/mempalace/pull/1142) (RELEASING.md, 2026-05-22), [#1494](https://github.com/MemPalace/mempalace/pull/1494) (recovery runbook, 2026-05-22), [#1487](https://github.com/MemPalace/mempalace/pull/1487) (rebuild_index progress, 2026-05-13), [#1024](https://github.com/MemPalace/mempalace/pull/1024) (configurable chunking, 2026-05-15), [#1459](https://github.com/MemPalace/mempalace/pull/1459) (empty-metadata sentinel, 2026-05-13) and [#1474](https://github.com/MemPalace/mempalace/pull/1474) (convo_miner bulk pre-fetch, 2026-05-13).

| PR | Status | Description |
|---|---|---|
| [#660](https://github.com/MemPalace/mempalace/pull/660) | CI green, awaiting review | L1 importance pre-filter |
| [#1005](https://github.com/MemPalace/mempalace/pull/1005) | CI green, Dialectician-acked | Warnings + sqlite BM25 top-up — never silently return fewer results than scope contains |
| [#1086](https://github.com/MemPalace/mempalace/pull/1086) | CI green, awaiting review | `mempalace export` CLI wrapper |
| [#1087](https://github.com/MemPalace/mempalace/pull/1087) | CI green, **rewritten 2026-04-26** per @igorls's review | `mempalace purge --wing/--room` via `delete(where=)` (no nuke-and-rebuild) |
| [#1094](https://github.com/MemPalace/mempalace/pull/1094) | CI green, awaiting review | Coerce `None` metadatas to `{}` at `ChromaCollection` boundary |
| [#1378](https://github.com/MemPalace/mempalace/pull/1378) | CI green | Hoist `CLOSET_RANK_BOOSTS` to module level + record VecRecall ablation finding |
| [#1382](https://github.com/MemPalace/mempalace/pull/1382) | CI green | Benchmarks UTF-8 encoding + ASCII print chrome on Windows |
| [#1484](https://github.com/MemPalace/mempalace/pull/1484) | CI pending | OpenCode source adapter on RFC 002 contract — co-authored with @JakobSachs |
| [#1508](https://github.com/MemPalace/mempalace/pull/1508) | CI pending | `symbol_header_prefix` kwarg in `chunk_text` |

## What's next

- **Publish Cat 9 end-to-end results** on the post-migration palace, with adapter parity numbers across the verbatim-first cohort.
- **Publish the multipass-structural-memory-eval harness** with adapters for MemPalace, Longhand, Celiums, mcp-memory-service.
- **Land P1 (derive hierarchy from cwd / transcript path) and P5 (temporal fact validity)** — the remaining open planned-work items; P0 (tags), P2 (decay/recency), and P3 (rating feedback) have shipped fork-side.
- **Agent-shaped CLI surface** — **shipped.** A fast direct-to-daemon CLI quartet — `mempalace list`, `mempalace graph`, `mempalace cypher`, `mempalace stats` — each with `--json`/`--format json` for non-MCP integration. These skip the MCP/AI round-trip and hit the daemon directly, so they're faster than the equivalent tool call. Prior art: Grafana's [GCX CLI](https://www.infoq.com/news/2026/04/grafana-loki-ai-agents/).
- **First-class support across AI coding agents** — Claude Code, OpenCode, Cursor, Aider, Gemini CLI, Codex CLI, Warp. Path: upstream's [RFC 002 source-adapter spec](https://github.com/MemPalace/mempalace/pull/990). Three cells: **read** (MCP, already agent-agnostic), **mine** (per-agent via RFC 002), **hook/event** (per-host or mining-on-cron fallback).

## Setup / Development

```bash
# Setup
git clone https://github.com/techempower-org/mempalace.git
cd mempalace
uv sync --extra dev                       # recommended; or pip install -e ".[dev]"

# Develop
uv run pytest tests/ -q                   # 5610 tests (benchmarks deselected)
uv run mempalace status                   # palace health
uv run ruff check . && uv run ruff format --check .

# Doc maintenance (canonical YAML + renderer, see CLAUDE.md)
./scripts/render-docs.py                  # regenerate FORK_CHANGELOG from docs/fork-changes/
./scripts/check-docs.sh                   # lint test count, fork hashes, render parity, upstream PR states

# Deploy fork main → palace-daemon on <palace-host>:8085
./scripts/deploy.sh                       # one command: push, sync, restart, health, import-check
```

## Fork change inventory

The full enumeration of fork-ahead changes. The canonical source is [`docs/fork-changes/`](docs/fork-changes/README.md) — one file per entry; [`FORK_CHANGELOG.md`](FORK_CHANGELOG.md) is regenerated from it and contains the complete open/pending table. Run `./scripts/check-docs.sh` to verify everything resolves to live state.

### Fork-change queue

<!-- BEGIN FORK-QUEUE -->
<!-- This table is generated by scripts/render-docs.py from docs/fork-changes/. Hand-edits will be overwritten. -->

| Description | Upstream PR | Fork commit |
|---|---|---|
| a timer reports when the rendered docs on main are behind, and can open the pull request | — | [`fb4c700`](https://github.com/techempower-org/mempalace/commit/fb4c700) |
| A fork-change resolver refusal stops the run instead of falling through to fork_pr | — | [`7144ca1`](https://github.com/techempower-org/mempalace/commit/7144ca1) |
| file names are kept after an ordinary key; a secret key's value is taken whatever follows it | — | [`6cf6d65`](https://github.com/techempower-org/mempalace/commit/6cf6d65) |
| A listed value that a later rule cuts free of its token is redacted in the same call | — | [`7c1073f`](https://github.com/techempower-org/mempalace/commit/7c1073f) |
| the query sanitizer is linear on long runs of spaces and of quotes | — | [`8792b8c`](https://github.com/techempower-org/mempalace/commit/8792b8c) |
| diary_write reads a one-row entry back before it reports success | — | [`4e92ebb`](https://github.com/techempower-org/mempalace/commit/4e92ebb) |
| A wing-filtered AGE backfill builds only that wing's palace structure | — | [`5f3a7f7`](https://github.com/techempower-org/mempalace/commit/5f3a7f7) |
| mempalace mined --limit 0 lists every source on the daemon route, in pages | — | [`f9052b0`](https://github.com/techempower-org/mempalace/commit/f9052b0) |
| regression tests for late appends, failed checkpoint saves and shared-table aliases | — | [`f28769a`](https://github.com/techempower-org/mempalace/commit/f28769a) |
| CI's postgres job runs the gateway runner's live tests, and a skip of them there is a failure | — | [`a555863`](https://github.com/techempower-org/mempalace/commit/a555863) |
| a failed re-mine on chroma no longer loses a drawer's triage verdict | — | [`48cdbd9`](https://github.com/techempower-org/mempalace/commit/48cdbd9) |
| replace_wing writes the changed pairs a batch at a time, new pairs with no primary-key lookup | — | [`dd9f414`](https://github.com/techempower-org/mempalace/commit/dd9f414) |
| search --budget-ms help says the budget is per hybrid request; its test stand-in is stricter | — | [`384542c`](https://github.com/techempower-org/mempalace/commit/384542c) |
| The postgres source manifest records no row for a path the write boundary rewrites | — | [`734771d`](https://github.com/techempower-org/mempalace/commit/734771d) |
| the conversation miner's paragraph chunker keeps breaks and indentation as written | — | [`07574b4`](https://github.com/techempower-org/mempalace/commit/07574b4) |
| A test pins that a diary entry's metadata gets the same redaction as its text on the postgres backend | — | [`8cba5c5`](https://github.com/techempower-org/mempalace/commit/8cba5c5) |
| a statement or lock timeout raises to the caller; it no longer drops the connection and re-runs the statement | — | [`52697e4`](https://github.com/techempower-org/mempalace/commit/52697e4) |
| `vault_hashes attribute` names the vault items whose values occur in a file of drawer rows | — | [`f491cbb`](https://github.com/techempower-org/mempalace/commit/f491cbb) |
| a drawer re-mined with changed text replaces its extracted KG edges instead of adding to them | — | [`276ccd6`](https://github.com/techempower-org/mempalace/commit/276ccd6) |
| the project miner opens each file relative to a verified root directory fd | — | [`9d8b3c2`](https://github.com/techempower-org/mempalace/commit/9d8b3c2) |
| the vault hash list is rebuilt within minutes of a vault edit, not on the next 3 h run | — | [`1487fca`](https://github.com/techempower-org/mempalace/commit/1487fca) |
| The convo miner reads session transcripts compressed to `<session>.jsonl.zst`, under the original `.jsonl` identity | — | [`e2f4c84`](https://github.com/techempower-org/mempalace/commit/e2f4c84) |
| `mempalace mined-status`: does the palace hold a complete, current mine of each transcript | — | [`854e64f`](https://github.com/techempower-org/mempalace/commit/854e64f) |
| `mine --workers N` no longer loses text appended to a file while it is being mined | — | [`183a250`](https://github.com/techempower-org/mempalace/commit/183a250) |
| The convo miner lists user lines that read as standing rules; `mempalace rules --since` prints them | — | [`b0f902e`](https://github.com/techempower-org/mempalace/commit/b0f902e) |
| adding a drawer's first text again no longer undoes an encoding repair | — | [`b166b95`](https://github.com/techempower-org/mempalace/commit/b166b95) |
| KG setup waits at most 2 s for the Drawer table before building its unique index | — | [`aba2b94`](https://github.com/techempower-org/mempalace/commit/aba2b94) |
| a metadata key that names a credential is told in any casing | — | [`975c413`](https://github.com/techempower-org/mempalace/commit/975c413) |
| adding the same text again in fewer rows no longer leaves the old layout's last rows behind | — | [`543a52b`](https://github.com/techempower-org/mempalace/commit/543a52b) |
| a hex credential under a metadata key like webhook_id or api_key_id is redacted | — | [`fd2875f`](https://github.com/techempower-org/mempalace/commit/fd2875f) |
| webhook ids inside JSON are redacted at any depth up to the caps; the text beside them is kept | — | [`70e4c5f`](https://github.com/techempower-org/mempalace/commit/70e4c5f) |
| a token-shaped run of few distinct characters is redacted unless it reads as a mask; a 64-hex key needs only 3 | — | [`035f6f1`](https://github.com/techempower-org/mempalace/commit/035f6f1) |
| The hybrid strategy's graph arms run in production (vector seeds and drawer-prefixed graph sources) | — | [`61bfdec`](https://github.com/techempower-org/mempalace/commit/61bfdec) |
| Every search path sanitizes the query and says what it changed | — | [`c1b09fb`](https://github.com/techempower-org/mempalace/commit/c1b09fb) |
| vault hash list skips RETIRED-/REVOKED- items and a login's UUID password declared public | — | [`dbc4d2d`](https://github.com/techempower-org/mempalace/commit/dbc4d2d) |
| `--mode auto` tries hybrid when bm25-fast filled the limit but found nothing curated | — | [`50b4370`](https://github.com/techempower-org/mempalace/commit/50b4370) |
| The batched KG write-through commits once its open transaction is 5 s old | — | [`5c8a325`](https://github.com/techempower-org/mempalace/commit/5c8a325) |
| a phase-reporting mine dumps every thread's stack to `<phase file>.stack` on SIGUSR1 | — | [`fbc8d22`](https://github.com/techempower-org/mempalace/commit/fbc8d22) |
| CI: the dispatch-only Windows and macOS jobs no longer fail the Tests run | — | [`39854ad`](https://github.com/techempower-org/mempalace/commit/39854ad) |
| short all-digit vault values are context-only; typed metadata skips the vault-hash pass | — | [`41e097a`](https://github.com/techempower-org/mempalace/commit/41e097a) |
| The plugin hooks.json declares SessionEnd once; a test refuses any duplicate key | — | [`a1e489c`](https://github.com/techempower-org/mempalace/commit/a1e489c) |
| the mine phase file names the step inside a file (lock, reconcile, refresh, write, purge), so a one-transcript mine that waits for hours says where | — | [`1a2e44d`](https://github.com/techempower-org/mempalace/commit/1a2e44d) |
| a listed vault value of 6-9 characters glued to a word by "-" is redacted | — | [`a5d0136`](https://github.com/techempower-org/mempalace/commit/a5d0136) |
| escaped letters in a JSONL PIN word or account label are read; decoded escapes forge no placeholder | — | [`683546e`](https://github.com/techempower-org/mempalace/commit/683546e) |
| optional search legs raise a MemoryError, edit hits atomically and name a closet open or rerank scorer failure | — | [`3560c61`](https://github.com/techempower-org/mempalace/commit/3560c61) |
| a PIN word takes every digit group on both sides of it, through the next paragraph | — | [`4a64a51`](https://github.com/techempower-org/mempalace/commit/4a64a51) |
| each drawer keeps the sha256 of its source path; mining reaches only that file's rows | — | [`a5b2c0e`](https://github.com/techempower-org/mempalace/commit/a5b2c0e) |
| The hybrid graph arm and RRF fusion no longer collapse live-filed drawers of one source | — | [`3262584`](https://github.com/techempower-org/mempalace/commit/3262584) |
| a PIN written in prose, and an account number beside it, are redacted | — | [`cf0a6fb`](https://github.com/techempower-org/mempalace/commit/cf0a6fb) |
| sync refuses a missing or database-less palace with exit 2, like purge, prune and mined | — | [`7b8d0c0`](https://github.com/techempower-org/mempalace/commit/7b8d0c0) |
| mine --dry-run on a convo .jsonl no longer creates, locks or prunes in the checkpoint store | — | [`f36e0ed`](https://github.com/techempower-org/mempalace/commit/f36e0ed) |
| kg-backfill-dash.sh reads its DSN from the daemon's env file, not a vault item that never existed | — | [`a041c2e`](https://github.com/techempower-org/mempalace/commit/a041c2e) |
| Verbatim always gets a mechanism, a property test that every mined drawer is a span of its source | — | [`e0a49a7`](https://github.com/techempower-org/mempalace/commit/e0a49a7) |
| a key literal under source_file, source_path or an id is redacted unless the value is a path, and a conflicting quote tail never hides the next named byte array | — | [`d156de0`](https://github.com/techempower-org/mempalace/commit/d156de0) |
| A fork-change entry with an unknown bucket or no area now fails the loader and check-docs | — | [`c8c4a91`](https://github.com/techempower-org/mempalace/commit/c8c4a91) |
| A pytest run with no test no longer leaves an empty mempalace_session_ dir in TMPDIR | — | [`9a94b92`](https://github.com/techempower-org/mempalace/commit/9a94b92) |
| The pg-upgrade runbooks check the KG extraction queue itself, and only after the workers restart | — | [`5ddbcb5`](https://github.com/techempower-org/mempalace/commit/5ddbcb5) |
| Tests that a crash mid-mine leaves the palace untouched, and that no new code drops a collection | — | [`7e6bdb2`](https://github.com/techempower-org/mempalace/commit/7e6bdb2) |
| A resumed transcript parse peaks at about 2x its transcript (about 3x for user-heavy text) plus O(tail), not 7x | — | [`402cdd6`](https://github.com/techempower-org/mempalace/commit/402cdd6) |
| The test suite fails any test that connects to a host other than this machine | — | [`6c7b7e6`](https://github.com/techempower-org/mempalace/commit/6c7b7e6) |
| A calibrator fit script, an operator guide, and one fitted reference calibrator shipped as opt-in data (no default) | — | [`8e2a330`](https://github.com/techempower-org/mempalace/commit/8e2a330) |
| A strong vault value glued inside a longer token is redacted | — | [`0ff37c0`](https://github.com/techempower-org/mempalace/commit/0ff37c0) |
| AGE `stats()` never walks the graph in a request path: a failed count is null with a reason, and the MCP server's KG statements time out after 5 s | — | [`b6d8e08`](https://github.com/techempower-org/mempalace/commit/b6d8e08) |
| A key written as a byte-array literal is redacted when its name is a key name | — | [`ae682a9`](https://github.com/techempower-org/mempalace/commit/ae682a9) |
| `mempalace search` leaves diff fragments, prompt echoes and tool receipts out, and still returns --limit real hits | — | [`17bcd95`](https://github.com/techempower-org/mempalace/commit/17bcd95) |
| A palace-public declaration also leaves out a hidden custom field equal to a declared value | — | [`c9a0dcf`](https://github.com/techempower-org/mempalace/commit/c9a0dcf) |
| The convo miner stamps drawers with the mtime from before the read, so text appended during a mine is mined next run | — | [`e235ece`](https://github.com/techempower-org/mempalace/commit/e235ece) |
| a test guard refuses sibling imports through the tests namespace, and the two left are loaded by file path | — | [`070eb9b`](https://github.com/techempower-org/mempalace/commit/070eb9b) |
| the nightly dream re-checks every accepted finding against the night, applies one that is no longer detected, and names the files of one that still is | — | [`2fc7b64`](https://github.com/techempower-org/mempalace/commit/2fc7b64) |
| a re-mine keeps a drawer's judged_class / judged_at / judges, and new text under a judged drawer is marked for a re-judge | — | [`7628458`](https://github.com/techempower-org/mempalace/commit/7628458) |
| the failure-shape recall harness ranks the record's own drawer, not any drawer that names its slug | — | [`6d03565`](https://github.com/techempower-org/mempalace/commit/6d03565) |
| auto-query fires on design intent (design, propose, a new hook/guard/tool) and searches all wings for prior art | — | [`c309d0b`](https://github.com/techempower-org/mempalace/commit/c309d0b) |
| drawers above chunk_size are redacted whole before splitting, so no secret straddles a cut | — | [`6c03766`](https://github.com/techempower-org/mempalace/commit/6c03766) |
| opt-in KG extraction through a gateway, with hard spend caps, pacing, a kill switch and exclusions | — | [`404445d`](https://github.com/techempower-org/mempalace/commit/404445d) |
| backfill-age: an interrupt raised while reading the error still gives the fallback line | — | [`3882d06`](https://github.com/techempower-org/mempalace/commit/3882d06) |
| backfill-age failure-line tests cover non-Exception errors, long names, a broken stderr and Windows | — | [`6e7cc1c`](https://github.com/techempower-org/mempalace/commit/6e7cc1c) |
| the hallway recompute writes only changed pairs; an unchanged wing writes 0 rows | — | [`623f8dc`](https://github.com/techempower-org/mempalace/commit/623f8dc) |
| backfill-age reads the DSN from MEMPALACE_POSTGRES_DSN, keeping the password out of argv | — | [`077e6e8`](https://github.com/techempower-org/mempalace/commit/077e6e8) |
| --json on every CLI verb; text-only verbs answer it with one JSON envelope | — | [`476dd45`](https://github.com/techempower-org/mempalace/commit/476dd45) |
| a re-mine of a growing Claude Code transcript reads only the bytes appended since the last mine | — | [`b4f2b3a`](https://github.com/techempower-org/mempalace/commit/b4f2b3a) |
| the nightly KG delete sweep reads MEMPALACE_POSTGRES_DSN from the dream's --key-file | — | [`49fa2c9`](https://github.com/techempower-org/mempalace/commit/49fa2c9) |
| a DigitalOcean, LiteLLM or base64-blob key right after a literal "%" is redacted again | — | [`081a46c`](https://github.com/techempower-org/mempalace/commit/081a46c) |
| redaction names Canvas LMS access tokens (an id, "~", 64 alphanumerics) in any mix of letters and digits | — | [`ccabc47`](https://github.com/techempower-org/mempalace/commit/ccabc47) |
| redaction takes private keys in more layouts, and keys after a URL-escaped line break | — | [`8add653`](https://github.com/techempower-org/mempalace/commit/8add653) |
| drawer deletes in the AGE graph run as plain SQL under an edge-table lock, never a Cypher DETACH DELETE, and edges a cached-plan writer leaves behind are collected | — | [`72afe78`](https://github.com/techempower-org/mempalace/commit/72afe78) |
| the vault hash list also covers password history, secret-labelled text fields and secrets in notes | — | [`c69855a`](https://github.com/techempower-org/mempalace/commit/c69855a) |
| the vault hash list stays current; a report-only diff, a max-age status and a systemd timer every 3 h | — | [`cc147d6`](https://github.com/techempower-org/mempalace/commit/cc147d6) |
| a dictionary-word password is listed context-only, redacted only after a credential cue; unhashable field types are skipped | — | [`c420851`](https://github.com/techempower-org/mempalace/commit/c420851) |
| every write is checked against a keyed hash list of the vault's secrets, so a bare password with no shape is redacted | — | [`7ad6042`](https://github.com/techempower-org/mempalace/commit/7ad6042) |
| a mine child takes its redact needles from the writer that spawned it, and the refresher fetches only items whose revision moved | — | [`25fb26f`](https://github.com/techempower-org/mempalace/commit/25fb26f) |
| the source_file lookup index carries id, so a common file's limited read stops walking the primary key | — | [`116337a`](https://github.com/techempower-org/mempalace/commit/116337a) |
| redaction takes bcrypt password hashes ($2a$/$2b$/$2y$) as their own strong kind | — | [`9929cad`](https://github.com/techempower-org/mempalace/commit/9929cad) |
| a slow or locked vault keeps the last good redact needles instead of refusing every write | — | [`bdf8f2f`](https://github.com/techempower-org/mempalace/commit/bdf8f2f) |
| index the judged-parent lookup keys; `mempalace lookup-indexes` builds missing ones online | — | [`2423c26`](https://github.com/techempower-org/mempalace/commit/2423c26) |
| a dream run reads its keys from 0600 env files named by --key-file, so a unit needs no EnvironmentFile= on a secrets file | — | [`2bd76b0`](https://github.com/techempower-org/mempalace/commit/2bd76b0) |
| a re-mine asks which drawers exist by id, never by source_file, and redaction never rewrites a source_file or an id with the broad shapes | — | [`42dfd33`](https://github.com/techempower-org/mempalace/commit/42dfd33) |
| a DigitalOcean GenAI key (sk-do-) is redacted on every write as its own kind, whatever the case of its body | — | [`2b200e4`](https://github.com/techempower-org/mempalace/commit/2b200e4) |
| redaction takes PEM private keys (OpenSSH, RSA, EC, DSA, PKCS#8, PGP) and PuTTY private lines | — | [`ea2d32d`](https://github.com/techempower-org/mempalace/commit/ea2d32d) |
| docs/specs/dream-inbox.md: the dream inbox's format, who may tick a line, and what acted means | — | [`0161990`](https://github.com/techempower-org/mempalace/commit/0161990) |
| the nightly dream can route each proposal that names a project to that project's inbox | — | [`5831c33`](https://github.com/techempower-org/mempalace/commit/5831c33) |
| LLM and embedding errors never repeat an endpoint's reply or reason, mask the URL, and keep no original exception | — | [`51c96db`](https://github.com/techempower-org/mempalace/commit/51c96db) |
| default search leaves out drawers flagged judged_class chatter or stale; --all-classes (all_classes=True) returns every drawer | — | [`b309a4e`](https://github.com/techempower-org/mempalace/commit/b309a4e) |
| a daemon job whose MCP tool reported isError fails; nested worktree paths collapse to the outer project | — | [`f7b742a`](https://github.com/techempower-org/mempalace/commit/f7b742a) |
| mempalace mine --wait-lock SECONDS — a scheduled mine waits a bounded time for the palace lock instead of failing at once | — | [`2c0cdd4`](https://github.com/techempower-org/mempalace/commit/2c0cdd4) |
| the dream judge's verdicts are kept in judged.json, so a pair judged once is not judged again and a night with the judge off still reports them | — | [`30447c9`](https://github.com/techempower-org/mempalace/commit/30447c9) |
| an "sk-" key of 20 to 1000 characters holding two of upper case, lower case and digits, such as a LiteLLM virtual key, is redacted on every write, and a bare OpenAI key is redacted to the end of its token | — | [`1cbc611`](https://github.com/techempower-org/mempalace/commit/1cbc611) |
| the nightly dream reads a symlinked memory folder once, reports a stopped judge as off instead of an error, and applies accepted decisions it can apply without judgement | — | [`36b5ce3`](https://github.com/techempower-org/mempalace/commit/36b5ce3) |
| the KG delete sweep only runs DETACH DELETE for ids that still have a vertex, gets its own statement limit, and is bounded by a 30-minute budget | — | [`2ffe1d7`](https://github.com/techempower-org/mempalace/commit/2ffe1d7) |
| drawer deletes reach the AGE graph again, even while KG write-through is paused; deleted ids are queued and the nightly dream run removes their vertices in batches (MEMPALACE_KG_DELETETHROUGH, default on) | — | [`9a72630`](https://github.com/techempower-org/mempalace/commit/9a72630) |
| the nightly dream, `python -m mempalace.dream nightly`, runs the inventory and the contradictions pass and publishes one dreams/v1 JSON document with stable proposal ids for a private review page; decided ids are never proposed again | — | [`bcb228f`](https://github.com/techempower-org/mempalace/commit/bcb228f) |
| dream day 2, `python -m mempalace.dream contradictions`, asks a local model whether a feedback memory contradicts a CLAUDE.md rule that governs it, on similarity-prefiltered pairs, and proposes only the contradictions | — | [`e80fc49`](https://github.com/techempower-org/mempalace/commit/e80fc49) |
| dream day 1, `python -m mempalace.dream inventory`, proposes oversized MEMORY.md indexes, CLAUDE.md rules with no named mechanism, and near-duplicate feedback memories, without editing any input | — | [`45e4377`](https://github.com/techempower-org/mempalace/commit/45e4377) |
| bare JWTs, base64 vault-item blobs, otpauth URIs, one-time codes, PINs, TOTP seeds and Bitwarden notes and secret custom fields are redacted on every write, and a Google client secret of any tail from 24 characters | — | [`6b9bb08`](https://github.com/techempower-org/mempalace/commit/6b9bb08) |
| a value printed beside a secret-ish name (an env dump, a config, a connection URL) is redacted on every write, and Google OAuth client secrets and every Slack token class are built-in shapes | — | [`6039e1d`](https://github.com/techempower-org/mempalace/commit/6039e1d) |
| a Claude Code transcript is normalized streamed, line by line, and a .jsonl is no longer skipped for being over the 500 MB whole-file cap, so long-running sessions keep reaching the palace | — | [`8108ade`](https://github.com/techempower-org/mempalace/commit/8108ade) |
| the session-manifest mine streams a transcript line by line instead of reading it whole, and no longer loses user messages that carry a raw U+2028, U+2029 or U+0085 | — | [`625faad`](https://github.com/techempower-org/mempalace/commit/625faad) |
| every backend write replaces credential-shaped text with a placeholder before it is stored, so a token printed in a session transcript never reaches a drawer, shared or private | — | [`9e07638`](https://github.com/techempower-org/mempalace/commit/9e07638) |
| an outline source adapter files every published document of an Outline wiki verbatim, one source per document, and an adapter re-run no longer re-embeds a drawer whose content and metadata are unchanged | — | [`71a247a`](https://github.com/techempower-org/mempalace/commit/71a247a) |
| a slack source adapter files the channels listed under slack_sources as one verbatim transcript per channel per day, and core files any record labelled sensitive into the private collection whatever adapter produced it | — | [`d568cce`](https://github.com/techempower-org/mempalace/commit/d568cce) |
| a transcript chunk already in the private collection stays private on every re-mine, so a drawer moved there by hand keeps its place without a marker | — | [`791afc5`](https://github.com/techempower-org/mempalace/commit/791afc5) |
| the convo miner files transcript chunks that carry a sensitive marker (a private path, a pasted call record, a live transcription) verbatim into the private collection, and moves a shared copy filed before the marker was known | — | [`9c719af`](https://github.com/techempower-org/mempalace/commit/9c719af) |
| a livekit-calls source adapter files phone-call transcripts into a private drawers collection that no search, status or wake-up path opens, and any adapter of privacy class sensitive is routed there | — | [`eaf20ea`](https://github.com/techempower-org/mempalace/commit/eaf20ea) |
| a new postgres palace gets an expression index on metadata->>'source_file', and the any-size scoped prefetch is taken only where pg_index shows that index, so a palace without it no longer turns every per-file lookup into a full scan | — | [`eb65e60`](https://github.com/techempower-org/mempalace/commit/eb65e60) |
| the KG delete-through deletes again; a Python list now reaches Cypher as a list, so delete_drawers' UNWIND matches its drawers instead of one JSON string, and its count is real | — | [`7189e6b`](https://github.com/techempower-org/mempalace/commit/7189e6b) |
| the KG write-through replaces a drawer's MENTIONS edges in three statements instead of CREATE-ing one more edge per mention on every re-file, so a re-mined drawer no longer gains a duplicate set of edges | — | [`2b7f7d5`](https://github.com/techempower-org/mempalace/commit/2b7f7d5) |
| on postgres a convo re-mine no longer re-stamps every unchanged chunk; completeness is recorded in one source-manifest row per (source_file, extract_mode), written last in the pass, so re-mining an appended live session updates its new chunks plus chunk 0 instead of every chunk | — | [`7357095`](https://github.com/techempower-org/mempalace/commit/7357095) |
| AGE knowledge-graph setup commits on every path through the Drawer-index check, so its connection no longer sits idle in transaction holding a snapshot after an early return | — | [`556d420`](https://github.com/techempower-org/mempalace/commit/556d420) |
| on postgres, tool_status reuses a result for 60 s, runs one build at a time, and when the count queries miss their timeout it serves the last result (marked stale, for up to 30 min) instead of falling back to the full metadata sweep | — | [`63aac38`](https://github.com/techempower-org/mempalace/commit/63aac38) |
| on postgres, a graph build serves for five minutes even after a write empties the graph cache, so a palace being mined no longer re-runs the room aggregate on nearly every graph_stats call | — | [`7eb0dae`](https://github.com/techempower-org/mempalace/commit/7eb0dae) |
| a Claude Code transcript's tool output that isn't text (a binary piped to stdout, or a minified-code line) is replaced by a marker giving its size before it is filed, so it no longer becomes drawers that recall surfaces as "essential story" | — | [`990d331`](https://github.com/techempower-org/mempalace/commit/990d331) |
| AGE knowledge-graph setup no longer counts duplicate Drawer ids when the drawer_id_unique index is already installed, so opening the graph stops running a COUNT(DISTINCT) over every Drawer row | — | [`c643e0b`](https://github.com/techempower-org/mempalace/commit/c643e0b) |
| on the postgres backend a paged get() that continues the previous page of the same filter reads `id > <last id>` instead of OFFSET, and a read that doesn't ask for documents no longer fetches them, so a full walk over the drawers table is linear in pages rather than quadratic | — | [`dba9212`](https://github.com/techempower-org/mempalace/commit/dba9212) |
| on postgres, build_graph runs one aggregate at a time and never falls back to a row walk when the aggregate fails; it serves the last good graph instead, or raises GraphUnavailableError when there is none, so a statement timeout under load no longer turns every graph_stats call into an OFFSET walk over every drawer | — | [`9a12d49`](https://github.com/techempower-org/mempalace/commit/9a12d49) |
| a convo mine of at most ten files reads only its own files' and wing's drawers before mining, instead of two scans of every drawer in the palace, so a one-file drain mine in the `money` wing spends 84 s in prefetch rather than two scans of 1.16M drawers | — | [`c19726e`](https://github.com/techempower-org/mempalace/commit/c19726e) |
| a convo mine reports its current phase and counts to the file named by MEMPALACE_MINE_PHASE_FILE, so a spawner can see where a slow or idle mine is spending its time | — | [`70c78e0`](https://github.com/techempower-org/mempalace/commit/70c78e0) |
| the auto-query classifier honours an optional MEMPALACE_AQ_DEADLINE, capping every daemon call to the time left and skipping calls with none, so a slow palace degrades to a receipt instead of a hook kill | — | [`b53bd60`](https://github.com/techempower-org/mempalace/commit/b53bd60) |
| the "no curated document in the top N" banner names the depth the search actually examined (30 after a deep fetch) instead of the limit, and JSON carries it as depth_examined | — | [`9078c99`](https://github.com/techempower-org/mempalace/commit/9078c99) |
| a wing-scoped search on postgres counts its scope in one statement instead of reading every drawer, so a 57K-drawer wing searches in 0.08 s (was 7 s) and the 217K-drawer 2g wing in 0.13 s (was 69 s) | — | [`b6ff33f`](https://github.com/techempower-org/mempalace/commit/b6ff33f) |
| the Claude Code plugin's MCP server runs the shipped mempalace-mcp console script again, so palace search works on any host instead of only where a hand-built venv exists | — | [`5558069`](https://github.com/techempower-org/mempalace/commit/5558069) |
| the postgres hallway store streams a full pass through a server-side cursor, so the entity-tunnel rebuild stops timing out on 2.6M rows | — | [`05b4974`](https://github.com/techempower-org/mempalace/commit/05b4974) |
| postgres get(limit, offset) pages in primary-key order, so offset walks stop missing 27-31% of a wing and duplicating about half | — | [`fe5516b`](https://github.com/techempower-org/mempalace/commit/fe5516b) |
| the JSON hallway store streams, so a mine no longer reaches 8 GB and gets OOM-killed on a 1.56 GB hallways.json | — | [`55811d1`](https://github.com/techempower-org/mempalace/commit/55811d1) |
| a daemon error object (-32003 busy, or any error body) is an ERROR with a code, never 0 hits | — | [`3aca75e`](https://github.com/techempower-org/mempalace/commit/3aca75e) |
| identical-text hits from different paths are collapsed before the curated deep fetch and the reserved slot | — | [`a5d8903`](https://github.com/techempower-org/mempalace/commit/a5d8903) |
| the search banner states the DEPTH, never the store — three cases keyed on curated_first_rank | — | [`0d44883`](https://github.com/techempower-org/mempalace/commit/0d44883) |
| failure-shape index follow-up: overlap columns, record-set and markdownlint gates, schema README | — | [`d950b11`](https://github.com/techempower-org/mempalace/commit/d950b11) |
| `mempalace reconcile-docs` queues a mine for every curated doc the palace missed | — | [`fdd0d7f`](https://github.com/techempower-org/mempalace/commit/fdd0d7f) |
| 401/403 are 64 and 404 stays 2; every daemon-failure JSON carries error, code and source | — | [`8408188`](https://github.com/techempower-org/mempalace/commit/8408188) |
| --limit 3 reaches the curated layer — conditional deep fetch plus one reserved, marked slot | — | [`69fd30c`](https://github.com/techempower-org/mempalace/commit/69fd30c) |
| check-docs step 8 — every merged fork PR must carry a fork-changes entry | — | [`9db6577`](https://github.com/techempower-org/mempalace/commit/9db6577) |
| 30 failure-shape records as drawers, a recall harness, and a section 5 that runs | — | [`42b3319`](https://github.com/techempower-org/mempalace/commit/42b3319) |
| daemon-strict `mempalace mine` sent `mode: null` and every mine 422'd | — | [`be81aa7`](https://github.com/techempower-org/mempalace/commit/be81aa7) |
| check-docs examines every mention of a PR, not just the first, and matches state words as words | — | [`7ed80f0`](https://github.com/techempower-org/mempalace/commit/7ed80f0) |
| a daemon outage exits 2 (palace unavailable), not 1 (no results) | — | [`4c6a8d0`](https://github.com/techempower-org/mempalace/commit/4c6a8d0) |
| check-docs must not match a PR number against a commit-sha prefix | — | [`80e2c29`](https://github.com/techempower-org/mempalace/commit/80e2c29) |
| the daemon-unreachable message is written once, not hand-copied at 22 places | — | [`58f8302`](https://github.com/techempower-org/mempalace/commit/58f8302) |
| `mempalace window` walks a wing chronologically; `mempalace source` lists one file's drawers in order | — | [`95a9385`](https://github.com/techempower-org/mempalace/commit/95a9385) |
| diary read/agents work without a configured identity; the hook keys entries on the harness name | — | [`7156162`](https://github.com/techempower-org/mempalace/commit/7156162) |
| `pending drain` plans before it posts; a daemon 4xx reads as a request error, not an outage | — | [`f7db659`](https://github.com/techempower-org/mempalace/commit/f7db659) |
| design spec for indexing failure SHAPES, keyed on the action about to be taken | — | [`43e6b0c`](https://github.com/techempower-org/mempalace/commit/43e6b0c) |
| purge / prune / mined share one open-and-refuse sequence and one exit-code contract | — | [`459efab`](https://github.com/techempower-org/mempalace/commit/459efab) |
| Entry shas resolve from the commit that added the entry file; strict check rejects an unresolved placeholder on main | — | [`b9d168a`](https://github.com/techempower-org/mempalace/commit/b9d168a) |
| KG write-through commits once per batch instead of once per drawer | — | [`41f1251`](https://github.com/techempower-org/mempalace/commit/41f1251) |
| `doctor --curated` reports curated docs newer than what the palace indexed | — | [`f308493`](https://github.com/techempower-org/mempalace/commit/f308493) |
| Curated hits order above the transcripts that quote them; diary hits say they have no source | — | [`7df8dee`](https://github.com/techempower-org/mempalace/commit/7df8dee) |
| Wake-up L1 stops leading with harness prompt-echo, diff fragments and tool-call receipts | — | [`6bdaade`](https://github.com/techempower-org/mempalace/commit/6bdaade) |
| mempalace tunnels --rebuild --wing W — refresh the derived graph on purpose | — | [`18fd745`](https://github.com/techempower-org/mempalace/commit/18fd745) |
| Batch tunnel persistence — a 2,000-tunnel rebuild goes from 37.9 s to 0.08 s | — | [`6f328ca`](https://github.com/techempower-org/mempalace/commit/6f328ca) |
| prune / status --json / compress / mined resolve the backend before any local-dir test, so a Postgres palace is no longer refused | — | [`525c339`](https://github.com/techempower-org/mempalace/commit/525c339) |
| Hallways move from a 1 GB monolithic JSON file to an opt-in postgres table | — | [`71f4e31`](https://github.com/techempower-org/mempalace/commit/71f4e31) |
| test_init's sys.path assertion resolves entries against cwd, so it stops failing in every linked worktree | — | [`e4d52a3`](https://github.com/techempower-org/mempalace/commit/e4d52a3) |
| Fork-change entries split one-per-file; entry shas verified by ancestry and resolved after merge | — | [`6da8775`](https://github.com/techempower-org/mempalace/commit/6da8775) |
| README install path documents putting the mempalace-mcp bridge on PATH | — | [`933602e`](https://github.com/techempower-org/mempalace/commit/933602e) |
| Checkpoint drawers carry the session id, not just the diary entry; session_id is validated | — | [`1a54838`](https://github.com/techempower-org/mempalace/commit/1a54838) |
| Legacy `hallways` delegates to `hallway list`; both surfaces share one limit rule | — | [`a404d10`](https://github.com/techempower-org/mempalace/commit/a404d10) |
| Postgres backend embeds through get_embedding_function() instead of rebuilding an ONNX session per call | — | [`4975b0a`](https://github.com/techempower-org/mempalace/commit/4975b0a) |
| Cached postgres connection reconnects once after a server-side disconnect instead of raising raw | — | [`d8564fc`](https://github.com/techempower-org/mempalace/commit/d8564fc) |
| `mempalace replay` asks the daemon to queue each mine instead of waiting on the palace write lock | — | [`823547f`](https://github.com/techempower-org/mempalace/commit/823547f) |
| purge/sync work on Postgres palaces, and a zero-match purge no longer looks like a success | — | [`1ff23c5`](https://github.com/techempower-org/mempalace/commit/1ff23c5) |
| Auto-query recognizes a session-resumption ask ("where were we", "catch me up") in both the shell pre-filter and the signal set | — | [`4c9f69b`](https://github.com/techempower-org/mempalace/commit/4c9f69b) |
| Post-compaction recovery: clear the auto-query dedupe and re-inject wake-up content, not a pointer | — | [`ddc6306`](https://github.com/techempower-org/mempalace/commit/ddc6306) |
| Every search hit carries source_kind (+ staleness when decidable) and the CLI renders the caveat | — | [`726fa97`](https://github.com/techempower-org/mempalace/commit/726fa97) |
| mempalace mine <file> --mode projects — targeted re-index of one curated document | — | [`180d8eb`](https://github.com/techempower-org/mempalace/commit/180d8eb) |
| Daemon-strict mine refuses to derive a wing from a document path it cannot classify locally | — | [`180d8eb`](https://github.com/techempower-org/mempalace/commit/180d8eb) |
| Postgres write path scrubs lone surrogates, nested metadata and ids, not just top-level NULs | — | [`4963eda`](https://github.com/techempower-org/mempalace/commit/4963eda) |
| Wing-scoped vector search no longer returns 0 rows: enable pgvector hnsw.iterative_scan per connection | — | [`2ea774d`](https://github.com/techempower-org/mempalace/commit/2ea774d) |
| Curated memory-file hits clear a lower confidence floor; harness prompt-echo drawers filtered as exhaust | — | [`31b74d9`](https://github.com/techempower-org/mempalace/commit/31b74d9) |
| mempalace doctor — one-screen health check of the memory workflow (bridge, daemon, wing, hooks, replay) | — | [`04dde83`](https://github.com/techempower-org/mempalace/commit/04dde83) |
| Only the MCP-server entrypoints parse argv at import; other importers get defaults (#409) | — | [`e3e0579`](https://github.com/techempower-org/mempalace/commit/e3e0579) |
| AGE knowledge-graph connection survives a bad query (rollback) and a dead socket (reconnect once) (#405) | — | [`2135df7`](https://github.com/techempower-org/mempalace/commit/2135df7) |
| Re-mine a transcript incrementally — embed only new or changed chunks; stored drawers are the watermark (#414) | — | [`cf1e997`](https://github.com/techempower-org/mempalace/commit/cf1e997) |
| Legacy hallways verb deprecated in favour of hallway list; now honours --json (#407) | — | [`1509c32`](https://github.com/techempower-org/mempalace/commit/1509c32) |
| Replay drops legacy whole-project convos requests instead of re-mining them forever (#426) | — | [`b5b774f`](https://github.com/techempower-org/mempalace/commit/b5b774f) |
| wake-up L1 skips bookkeeping drawers (AUTO-SAVE, manifests) and ranks curated memory files first (#421 #423) | — | [`a4012dd`](https://github.com/techempower-org/mempalace/commit/a4012dd) |
| tool_checkpoint forwards session_id to the diary write; declared in both tool schemas (#408) | — | [`e5e31f0`](https://github.com/techempower-org/mempalace/commit/e5e31f0) |
| Hooks ask the daemon to run checkpoint mines in the background (202 + serial drain) — no more 30s timeouts, journaled replays, and double mines | — | [`79b192b`](https://github.com/techempower-org/mempalace/commit/79b192b) |
| Thin-vector warning no longer tells pgvector users to rebuild an HNSW index | — | [`43d3a28`](https://github.com/techempower-org/mempalace/commit/43d3a28) |
| Checkpoint ingest mines THIS transcript, not the whole project dir (#414/#426 mechanism) | — | [`16a5236`](https://github.com/techempower-org/mempalace/commit/16a5236) |
| Auto-query signal quality: user's-words depth query + wing inventory, peer-block stripping, identifier signals via BM25 fast route, exhaust filter, 0.50 floor, per-session dedupe, curated-first, visible receipts (#419 #420 #422 #424) | — | [`0d92cef`](https://github.com/techempower-org/mempalace/commit/0d92cef) |
| Sync upstream/develop through v3.9.0 (e8098348): 101 commits — durable config writes, strategy-aware candidate pools, BM25-under-threshold admission, search hub-forward, embeddinggemma batch override, cli_compatible search | — | [`09713d9`](https://github.com/techempower-org/mempalace/commit/09713d9) |
| CLI wave 3/3: `mempalace diary`, `kg`, `walk` and `rate` first-class verbs (#354, #357, #359, #361) | — | [`ff9ee22`](https://github.com/techempower-org/mempalace/commit/ff9ee22) |
| CLI wave 2/3: `mempalace wings`, `taxonomy`, `aaak spec`, `hallway`, `checkpoint --dry-run` (#356, #358, #360, #362) | — | [`2848e96`](https://github.com/techempower-org/mempalace/commit/2848e96) |
| CLI wave 1/3: `mempalace drawer get\|add\|delete\|update` and `duplicate check` (#355, #363) | — | [`836d1a1`](https://github.com/techempower-org/mempalace/commit/836d1a1) |
| Sync upstream/develop through v3.8.0 (3e56979f): 166 commits — date-window search (since/before), openai-compat embeddings, RFC 002 adapter dispatch (#2062), mcp_proxy entry point, chunk_total metadata; ancestry repaired so future syncs replay only new commits | — | [`b3527b1`](https://github.com/techempower-org/mempalace/commit/b3527b1) |
| Sync upstream/develop through v3.7.0 (8516db7f): 433 commits — hub forward, temp-collection repair promote, round-trippable drawer IDs, kg_supersede, HNSW CLI fence, 62 conflict files resolved | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| Postgres backend: _coerce_wing write guard — wing-less writes land in 'general' (not the '' column default) and separator/case variants normalize; scripts/wing_hygiene.py migrates the historical rows (dry-run default) | — | [`979da51`](https://github.com/techempower-org/mempalace/commit/979da51) |
| sync-outline: empty-secret env vars fall back to documented defaults; unreachable nightly cron retired (0-for-41 by construction) — workflow_dispatch stays | — | [`5227da4`](https://github.com/techempower-org/mempalace/commit/5227da4) |
| Searcher: restore mempalace_search on postgres — guard capability-path conversion in union merge (UnboundLocalError since the 2026-07-02 sync) | — | [`96f83d7`](https://github.com/techempower-org/mempalace/commit/96f83d7) |
| Auto-query: TTL cache for the deterministic depth-refresh injection — repeat fires 0ms vs ~850ms daemon round-trip | — | [`be903e6`](https://github.com/techempower-org/mempalace/commit/be903e6) |
| Sync upstream/develop through da5a48c (post-v3.5.0): remote MCP server w/ TLS + read-only, graph auto-population, Qdrant facets, list_drawers date filters, 213 commits | — | [`b46f18d`](https://github.com/techempower-org/mempalace/commit/b46f18d) |
| Auto-query firing fixes: frozen turn counter, dead wing scoring, lowercase entities, turn-1 cadence | — | [`fad3e27`](https://github.com/techempower-org/mempalace/commit/fad3e27) |
| Auto-query: periodic depth signal, unknown-entity 0->1 bump, broader temporal patterns | — | [`864d7a4`](https://github.com/techempower-org/mempalace/commit/864d7a4) |
| Sync upstream/develop through v3.5.0 (73e74bf): MCP HTTP transport, source_file filter, checkpoint tool, SessionEnd hook, 185 commits | — | [`8711e1c`](https://github.com/techempower-org/mempalace/commit/8711e1c) |
| Restore concurrent file mining via parallel-prepare/serial-write (regression from a dropped sync hunk); opt-in --workers | — | [`42a107b`](https://github.com/techempower-org/mempalace/commit/42a107b) |
| Sync upstream/develop through v3.4.0 (2ec4bae): RFC-001 backend stack, diary checkpoints restored, 113 commits | — | [`373fdf2`](https://github.com/techempower-org/mempalace/commit/373fdf2) |
| auto_wake: opt-in wake-on-demand for a sleeping palace-daemon host (wake command + /health poll + single retry) | — | [`8e0d896`](https://github.com/techempower-org/mempalace/commit/8e0d896) |
| AGE graph-walk: auto edge-endpoint indexes in backfill + bind anonymous RELATION targets (mempalace#335) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| pluggable adaptmem_ft encoder backend selectable via MEMPALACE_EMBEDDING_MODEL (closes #308) | — | [`5fba6d8`](https://github.com/techempower-org/mempalace/commit/5fba6d8) |
| README.md landscape table — refresh upstream MemPalace star count from ~23K → ~53K (current 2026-05-28) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| README.md + docs/ECOSYSTEM.md — soften 'engram-2 17% E2E QA' framing per the 2026-05-24 research doc's unsubstantiated finding (#319) | — | [`ddf00b4`](https://github.com/techempower-org/mempalace/commit/ddf00b4) |
| kg_llm_extractor rewrites AGE dollar-quote tag in triples so drawers indexing palace source code don't fail at add_triple (#313) | — | [`3fb9428`](https://github.com/techempower-org/mempalace/commit/3fb9428) |
| scripts/maintain-fork-changes.py + ship-prep step 1: resolve commit:HEAD placeholders and de-dup yaml entries (#316) | — | [`9060e09`](https://github.com/techempower-org/mempalace/commit/9060e09) |
| scripts/ship-prep.sh — one command bumps README test count and runs all three doc renderers (#312) | — | [`4677db8`](https://github.com/techempower-org/mempalace/commit/4677db8) |
| mempalace_search MCP input schema accepts fusion_mode (convex\|rrf) and forwards to search_memories (#302) | — | [`f753ec4`](https://github.com/techempower-org/mempalace/commit/f753ec4) |
| scripts/check-docs.sh finds pytest via main checkout when run from a worktree, fails hard instead of silently skipping test-count check (#311) | — | [`1d19a8b`](https://github.com/techempower-org/mempalace/commit/1d19a8b) |
| kg_triple_worker retries add_triple within-worker on transient psycopg errors instead of abandoning to lease-reclaim (#298) | — | [`36c0b02`](https://github.com/techempower-org/mempalace/commit/36c0b02) |
| mempalace_kg_stats returns structured backend-unavailable envelope on transient psycopg failures (#299) | — | [`8fd0b01`](https://github.com/techempower-org/mempalace/commit/8fd0b01) |
| mempalace why + tunnels — explain a drawer + inventory cross-wing tunnels (slice of #191) | — | [`fdcd0b4`](https://github.com/techempower-org/mempalace/commit/fdcd0b4) |
| RRF vs convex-blend rerank — A/B measurement on our corpus (#162) | — | [`ea5d567`](https://github.com/techempower-org/mempalace/commit/ea5d567) |
| KG triples gain SPOC context slot + worker auto-derives valid_from from drawer metadata (#161) | — | [`b87ce05`](https://github.com/techempower-org/mempalace/commit/b87ce05) |
| mempalace bulk-move — multi-drawer metadata relocation by source wing/room (#191) | — | [`6d7308d`](https://github.com/techempower-org/mempalace/commit/6d7308d) |
| mempalace move — fast direct-to-daemon single-drawer wing/room relocation (#191) | — | [`b46c893`](https://github.com/techempower-org/mempalace/commit/b46c893) |
| mempalace stats migrates to GET /stats REST + exposes graph/status sections (#191) | — | [`ab056de`](https://github.com/techempower-org/mempalace/commit/ab056de) |
| mempalace cypher — read-only Cypher query CLI (#191) | — | [`32a41b1`](https://github.com/techempower-org/mempalace/commit/32a41b1) |
| mempalace graph — fast direct-to-daemon KG structural snapshot (#191) | — | [`499f42d`](https://github.com/techempower-org/mempalace/commit/499f42d) |
| mempalace list — fast direct-to-daemon drawer browser (#191) | — | [`257137b`](https://github.com/techempower-org/mempalace/commit/257137b) |
| Recency decay weighting in search + mempalace prune --stale-days CLI (#158) | — | [`558d327`](https://github.com/techempower-org/mempalace/commit/558d327) |
| mempalace_rate_memory MCP tool + bounded rating signal in search ranking (#159) | — | [`583536c`](https://github.com/techempower-org/mempalace/commit/583536c) |
| Formalize wing/room derivation order; demote entity detector to last-resort hint (#157) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| RRF fusion mode + convex-vs-RRF A/B harness (#162) | [#247](https://github.com/MemPalace/mempalace/pull/247) | [`6c9d10c`](https://github.com/techempower-org/mempalace/commit/6c9d10c) |
| mempalace stats: add ROOMS breakdown (drawer count by room) to the dashboard | — | [`1673465`](https://github.com/techempower-org/mempalace/commit/1673465) |
| Calibrated confidence field on search results + Brier-score eval column | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| Evaluation doc: curated-authority vs auto-mined separation (#202) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| Apply AGE statement_timeout in same transaction as cypher() (PR #228 follow-up) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| LLM-based KG triple extraction: queue table, async worker, llama.cpp on the palace host | — | [`59ac0bc`](https://github.com/techempower-org/mempalace/commit/59ac0bc) |
| Promote verbatim-vs-derivative essay from research/ to README (#170) | — | [`6a264d9`](https://github.com/techempower-org/mempalace/commit/6a264d9) |
| mempalace stats — palace analytics dashboard (#191) | — | [`6f994fb`](https://github.com/techempower-org/mempalace/commit/6f994fb) |
| CLI wiring: mempalace mine --source <adapter> (#57) | — | [`5ed9fa7`](https://github.com/techempower-org/mempalace/commit/5ed9fa7) |
| Warp terminal source adapter (#62) | — | [`2e85585`](https://github.com/techempower-org/mempalace/commit/2e85585) |
| OpenCode adapter smoke test against real DB (#56) | — | [`a9ed72b`](https://github.com/techempower-org/mempalace/commit/a9ed72b) |
| Codex, Gemini, and Aider source adapters (#61, #59) | — | [`0c23165`](https://github.com/techempower-org/mempalace/commit/0c23165) |
| Filesystem + conversation source adapters (#63) | — | [`9a1facf`](https://github.com/techempower-org/mempalace/commit/9a1facf) |
| Widen auto-query signal patterns for natural recall phrases | — | [`33e780e`](https://github.com/techempower-org/mempalace/commit/33e780e) |
| Native rename_wing backend operation + CLI command (#154) | — | [`d045f83`](https://github.com/techempower-org/mempalace/commit/d045f83) |
| Standalone essay: the verbatim-vs-derivative axis (#47) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| Research doc: uncertainty-aware retrieval analysis (#84) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| Design doc: scope/collection filter on mempalace_search (#76) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| Agent-shaped CLI surface — --json / --quiet for non-MCP integration | — | [`25ed900`](https://github.com/techempower-org/mempalace/commit/25ed900) |
| Design eval: multi-palace separation — curated vs auto-mined (#45) | — | [`43547c4`](https://github.com/techempower-org/mempalace/commit/43547c4) |
| Document .sh shim delegation to palace-daemon (counter-position to upstream #1069) | — | [`bf0a4d0`](https://github.com/techempower-org/mempalace/commit/bf0a4d0) |
| Honor ~/.mempalace/RETIRED marker — refuse default palace, surface retire message | — | [`798cf14`](https://github.com/techempower-org/mempalace/commit/798cf14) |
| Empty repo .opencode/opencode.json mcp block — disabled flag wasn't being respected | — | [`7133eee`](https://github.com/techempower-org/mempalace/commit/7133eee) |
| Drop \$comment from .opencode/opencode.json — schema rejects unknown root keys | — | [`637bb01`](https://github.com/techempower-org/mempalace/commit/637bb01) |
| Disable repo-level MCP entry by default + venv-python fallback | — | [`47018e5`](https://github.com/techempower-org/mempalace/commit/47018e5) |
| Stub resources/list + prompts/list so MCP clients stop ERROR-logging on connect | — | [`6ca0670`](https://github.com/techempower-org/mempalace/commit/6ca0670) |
| Bundled OpenCode live-capture plugin that bypasses option-K v1.2.1 bugs (filed upstream as #4, #5) | — | [`5522623`](https://github.com/techempower-org/mempalace/commit/5522623) |
| Documented OpenCode integration recipe (read-side MCP + push plugin + retrospective adapter) | — | [`60dc9e6`](https://github.com/techempower-org/mempalace/commit/60dc9e6) |
| .opencode/opencode.json — repo-root MCP config so opencode picks up mempalace automatically | [#1567](https://github.com/MemPalace/mempalace/pull/1567) (CLOSED) | [`ba16b82`](https://github.com/techempower-org/mempalace/commit/ba16b82) |
| OpenCodeSourceAdapter (RFC 002) — retrospective ingest of OpenCode SQLite sessions | [#1484](https://github.com/MemPalace/mempalace/pull/1484) (OPEN) | [`2ffe652`](https://github.com/techempower-org/mempalace/commit/2ffe652) |
| mempalace_walk_palace MCP tool — agent walks the palace via AGE Cypher | — | [`8022ecb`](https://github.com/techempower-org/mempalace/commit/8022ecb) |
| Backfill AGE graph from existing drawer table — restartable, checkpointed | — | [`b3f0206`](https://github.com/techempower-org/mempalace/commit/b3f0206) |
| Wing/Room/Drawer hierarchy as native AGE nodes; Cypher MATCH walks palace structure | — | [`ff583c0`](https://github.com/techempower-org/mempalace/commit/ff583c0) |
| Write-through middleware on PostgresCollection — entities populate AGE on every drawer write | — | [`3321d83`](https://github.com/techempower-org/mempalace/commit/3321d83) |
| KnowledgeGraphAGE API parity with SQLite KG: add_entity, invalidate, query_entity, query_relationship, timeline, seed_from_entity_facts | — | [`ff7187d`](https://github.com/techempower-org/mempalace/commit/ff7187d) |
| Pending-writes journal + replay so daemon outages stop being silent | — | [`0c34464`](https://github.com/techempower-org/mempalace/commit/0c34464) |
| MCP server distinguishes 'backend unreachable' from 'no palace found' | — | [`0c34464`](https://github.com/techempower-org/mempalace/commit/0c34464) |
| Defense-in-depth metadata sanitizer at the chromadb-client chokepoint | — | [`f499814`](https://github.com/techempower-org/mempalace/commit/f499814) |
| Route Stop/PreCompact hooks through palace-daemon/clients/hook.py | — | [`42ded2e`](https://github.com/techempower-org/mempalace/commit/42ded2e) |
| KnowledgeGraphAGE skeleton — Apache AGE graph bootstrap over psycopg2 | — | [`a3ee623`](https://github.com/techempower-org/mempalace/commit/a3ee623) |
| README pivots to the four-layer model + Auto Dream as vindication of the verbatim-vs-derivative axis | — | [`55b36ca`](https://github.com/techempower-org/mempalace/commit/55b36ca) |
| CI: gate postgres-backend tests against a pgvector service container | — | [`da0bdbb`](https://github.com/techempower-org/mempalace/commit/da0bdbb) |
| PostgreSQL backend via #665 cherry-pick + fork-side adaptations + smoke tests | [#665](https://github.com/MemPalace/mempalace/pull/665) (OPEN) | [`5e90c72`](https://github.com/techempower-org/mempalace/commit/5e90c72) |
| daemon-route `mempalace status` / `search` / `mine` when PALACE_DAEMON_URL is set | — | [`22ef562`](https://github.com/techempower-org/mempalace/commit/22ef562) |
| daemon-route `mcp_server.py` via the `handle_request` JSON-RPC chokepoint | — | [`41359ba`](https://github.com/techempower-org/mempalace/commit/41359ba) |
| Preserve dashed project names in transcript-derived wings | [#10](https://github.com/MemPalace/mempalace/pull/10) | [`d76134d`](https://github.com/techempower-org/mempalace/commit/d76134d) |
| Drop wing_ prefix from transcript-derived wings to converge with operator mines | [#9](https://github.com/MemPalace/mempalace/pull/9) | [`86d4700`](https://github.com/techempower-org/mempalace/commit/86d4700) |
| Retire mempalace_session_recovery collection + read tool | [#8](https://github.com/MemPalace/mempalace/pull/8) | [`0b945e1`](https://github.com/techempower-org/mempalace/commit/0b945e1) |
| mempalace mined + purge --source-file (mining management surface) | [#7](https://github.com/MemPalace/mempalace/pull/7) | [`2e6ced9`](https://github.com/techempower-org/mempalace/commit/2e6ced9) |
| Drop hook-side checkpoint diary writes — verbatim-only architecture | [#6](https://github.com/MemPalace/mempalace/pull/6) | [`69768fc`](https://github.com/techempower-org/mempalace/commit/69768fc) |
| Restore transcript ingest via daemon /mine when PALACE_DAEMON_URL is set | [#2](https://github.com/MemPalace/mempalace/pull/2) | [`09d2ca6`](https://github.com/techempower-org/mempalace/commit/09d2ca6) |
| `hook_verbatim_mode` config flag preserves system tags + full tool I/O during transcript ingest | — | [`ef98961`](https://github.com/techempower-org/mempalace/commit/ef98961) |
| Retire the `kind=` filter — structural split made it inert | — | [`7ba28dc`](https://github.com/techempower-org/mempalace/commit/7ba28dc) |
| Hoist CLOSET_RANK_BOOSTS to module level + record VecRecall ablation finding | — | [`3cb03f3`](https://github.com/techempower-org/mempalace/commit/3cb03f3) |
| Strip embedded API key from .claude-plugin/ manifests; rely on env inheritance | — | [`9f91e18`](https://github.com/techempower-org/mempalace/commit/9f91e18) |
| Cherry-pick #1094 — coerce None metadatas at chromadb boundary | [#1094](https://github.com/MemPalace/mempalace/pull/1094) (OPEN) | [`43d728d`](https://github.com/techempower-org/mempalace/commit/43d728d) |
| Cherry-pick #1087 rewrite — collection.delete(where=) instead of nuke-and-rebuild | [#1087](https://github.com/MemPalace/mempalace/pull/1087) (OPEN) | [`366a9ad`](https://github.com/techempower-org/mempalace/commit/366a9ad) |
| Canonical YAML manifest + renderer for fork-ahead docs | — | [`5a01aec`](https://github.com/techempower-org/mempalace/commit/5a01aec) |
| Phase D migration + PreCompact recovery write | — | [`42817d7`](https://github.com/techempower-org/mempalace/commit/42817d7) |
| Surface drawer_id in search/diary/recovery payloads | — | [`9a8bb77`](https://github.com/techempower-org/mempalace/commit/9a8bb77) |
| Cherry-pick #1085 — batch ChromaDB inserts in miner (10–30× faster) | [#1085](https://github.com/MemPalace/mempalace/pull/1085) (CLOSED) | [`6be6fff`](https://github.com/techempower-org/mempalace/commit/6be6fff) |
| scripts/deploy.sh — one-command Syncthing-aware redeploy | — | [`8252025`](https://github.com/techempower-org/mempalace/commit/8252025) |
| Phases A–C of the checkpoint collection split | — | [`e266365`](https://github.com/techempower-org/mempalace/commit/e266365) |
| kind= filter on search_memories excludes Stop-hook checkpoints (transitional) | — | [`f9f5cc4`](https://github.com/techempower-org/mempalace/commit/f9f5cc4) |
<!-- END FORK-QUEUE -->

### Recently merged into upstream

- **2026-05-22:** [#1142](https://github.com/MemPalace/mempalace/pull/1142) (`docs/RELEASING.md`), [#1494](https://github.com/MemPalace/mempalace/pull/1494) (recovery runbook for chromadb dimensionality=None corruption)
- **2026-05-15:** [#1024](https://github.com/MemPalace/mempalace/pull/1024) — Configurable `chunk_size` / `chunk_overlap` / `min_chunk_size` exposed via `MempalaceConfig`
- **2026-05-13:** [#1487](https://github.com/MemPalace/mempalace/pull/1487) (`rebuild_index` progress callback), [#1459](https://github.com/MemPalace/mempalace/pull/1459) (empty-metadata sentinel), [#1474](https://github.com/MemPalace/mempalace/pull/1474) (convo_miner bulk pre-fetch)
- **2026-05-06 (in v3.3.5):** [#1377](https://github.com/MemPalace/mempalace/pull/1377) — `_get_collection` retry-once + log-on-failure (co-authored from this fork via the closed #1286)
- **2026-05-01 (post-v3.3.4):** [#1262](https://github.com/MemPalace/mempalace/pull/1262), [#1289](https://github.com/MemPalace/mempalace/pull/1289), [#1303](https://github.com/MemPalace/mempalace/pull/1303)
- **2026-04-26:** [#1173](https://github.com/MemPalace/mempalace/pull/1173), [#1177](https://github.com/MemPalace/mempalace/pull/1177), [#1198](https://github.com/MemPalace/mempalace/pull/1198), [#1201](https://github.com/MemPalace/mempalace/pull/1201)
- **2026-04-23:** [#659](https://github.com/MemPalace/mempalace/pull/659) — diary `wing` parameter
- **2026-04-22:** [#661](https://github.com/MemPalace/mempalace/pull/661), [#673](https://github.com/MemPalace/mempalace/pull/673), [#1021](https://github.com/MemPalace/mempalace/pull/1021)
- **2026-04-21 (in v3.3.2):** [#1000](https://github.com/MemPalace/mempalace/pull/1000), [#1023](https://github.com/MemPalace/mempalace/pull/1023), [#681](https://github.com/MemPalace/mempalace/pull/681)
- **2026-04-18:** [#999](https://github.com/MemPalace/mempalace/pull/999) — None-metadata guards across 8 read paths
- **In v3.3.0:** [#664](https://github.com/MemPalace/mempalace/pull/664), [#682](https://github.com/MemPalace/mempalace/pull/682), [#683](https://github.com/MemPalace/mempalace/pull/683), [#684](https://github.com/MemPalace/mempalace/pull/684), [#635](https://github.com/MemPalace/mempalace/pull/635) (via #667)

### Closed (superseded or withdrawn)

- [#1085](https://github.com/MemPalace/mempalace/pull/1085) (cherry-pick — closed by @midweste 2026-05-16, superseded by merged upstream [#1185](https://github.com/MemPalace/mempalace/pull/1185))
- [#1286](https://github.com/MemPalace/mempalace/pull/1286) (drifted; @igorls closed and re-extracted the surgical fix as #1377 with co-author credit)
- [#1171](https://github.com/MemPalace/mempalace/pull/1171) (cross-process write lock — superseded by #976 + daemon-strict)
- [#1146](https://github.com/MemPalace/mempalace/pull/1146), [#1115](https://github.com/MemPalace/mempalace/pull/1115), [#629](https://github.com/MemPalace/mempalace/pull/629), [#632](https://github.com/MemPalace/mempalace/pull/632), [#662](https://github.com/MemPalace/mempalace/pull/662), [#663](https://github.com/MemPalace/mempalace/pull/663), [#738](https://github.com/MemPalace/mempalace/pull/738), [#1036](https://github.com/MemPalace/mempalace/pull/1036) — all superseded

## Sources

### Synthesis and research

- [**The Verbatim-vs-Derivative Axis**](docs/research/verbatim-vs-derivative-axis.md) — standalone treatment of [Principle 1](docs/ARCHITECTURE.md#1-verbatim-vs-derivative-is-the-canonical-axis). Structural argument, the April-May 2026 recovery-collection episode (210× token-budget gap closed by one structural change), and Anthropic's Dreams API as independent vendor-API ratification of the same axis.
- [**True Memory vs MemPalace**](docs/research/2026-05-24-true-memory-comparison.md) — six-vs-four layers, benchmark comparison, convergent verbatim-first design.
- [**Memory System Benchmarks (2026-05)**](docs/research/2026-05-24-memory-system-benchmarks.md) — LongMemEval/LoCoMo/BEAM landscape survey across 20+ systems.
- [**Three Patterns for Agent Memory**](docs/research/three-patterns-for-agent-memory.md) — Familiar / RLM / parallel hybrid on jp-realm-v0.1; invocation as bottleneck.

See [`docs/BIBLIOGRAPHY.md`](docs/BIBLIOGRAPHY.md) for the complete documentation index and external references.

## License

MIT — see [LICENSE](LICENSE).

<!-- Link Definitions (scripts/check_versions.py reads version-shield) -->
[version-shield]: https://img.shields.io/badge/version-3.11.0-4dc9f6?style=flat-square&labelColor=0a0e14
