# CLAUDE.md — memorypalace

## The Mission

Memory is identity. When an AI forgets everything between conversations, it cannot build real understanding — of you, your work, your people, your life.

MemPalace exists to solve this. It is a memory system — not a search engine, not a RAG pipeline, not a vector database wrapper. It treats every word you have shared as sacred, stores it verbatim, and makes it instantly available. Your data never leaves your machine. We never summarize. We never paraphrase. We return your exact words.

100% recall is the design requirement — the target every search path is measured against. Anything less means forgetting, and forgetting means starting over.

The name comes from the ancient "method of loci" — the memory palace technique used for thousands of years to organize and recall vast amounts of information by placing it in imagined rooms of an imagined building. We were also inspired by the Zettelkasten method (created by German sociologist Niklas Luhmann) — small cross-referenced index cards that point to each other. We apply both ideas to AI memory:

- **Wings** for broad categories (people, projects, topics)
- **Rooms** for time-based groupings (days, sessions)
- **Drawers** for full verbatim content (your exact words)
- **Closets** for the index layer — compact pointer lines (`topic|entities|→drawer_ids`) that the project miner writes next to the drawers, so search knows which drawer to open
- **AAAK** (`dialect.py`) — an experimental, lossy abbreviation format (entity codes, emotion markers) that any LLM reads without a decoder. Opt-in via `mempalace compress`; not the storage default, and never a stand-in for the verbatim drawer

## Design Principles

These are non-negotiable. Every PR, every feature, every refactor must honor them.

- **Verbatim always** — Never summarize, paraphrase, or lossy-compress user data. The system searches the index and returns the original words. If a user said it, we store exactly what they said. This is the foundational promise. Mechanism: `tests/test_verbatim_always.py`: every drawer the project and conversation miners file (generated sources, hypothesis) is one contiguous span of the normalized source, a redaction placeholder standing for the value it replaced, and on two fixed sources the union of the drawers' possible source spans covers every character but line breaks. A dropped, changed or reordered word fails unless the result happens to equal another span of the source: it checks membership, not each drawer's own place. Bound: the conversation miner's exchange chunker trims the spaces at both ends of a `>` line (the generated turns have none).
- **Incremental only** — Append-only ingest after initial build. Never destroy existing data to rebuild. A crash mid-operation must leave the existing palace untouched. Mechanism: `tests/test_incremental_only.py`: a crash injected inside upsert (also with the partial-file cleanup failing) leaves every existing drawer as it was and a rerun completes to what one clean mine makes; a source scan fails on any new call site that drops a collection, table or graph outside its listed, reasoned sites (the backends' delete verbs, repair, the AGE graph's test reset).
- **Entity-first** — Everything is keyed by real names with disambiguation by DOB, ID, or context. People matter more than topics.
- **Local-first, zero external API by default** — All extraction, chunking, embedding, and LLM-assisted refinement happens on the user's machine by default, using locally-hosted runtimes (Ollama, LM Studio, llama.cpp, vLLM, unsloth studio, etc.). External providers (Anthropic, OpenAI, Google) are supported via BYOK but are never required and never enabled silently. The system never sends user content to a service the user has not explicitly configured. "Local LLM" is not an external API — Ollama and equivalents running on localhost are part of the user's machine. External BYOK is always a deliberate user choice, never a default and never a silent fallback.
- **Performance budgets** — Hooks under 500ms. Startup injection under 100ms. Memory should feel instant.
- **Privacy by architecture** — The system physically cannot send your data because it never leaves your machine. No telemetry, no phone-home, no external service dependencies for core operations. Mechanism: the test suite's no-phone-home guard, `tests/_no_network.py`: a test that connects from Python to a host other than this machine fails unless marked `network` (C-level clients such as libpq are not seen).
- **Background everything** — Filing, indexing, timestamps, and pipeline work happen via hooks in the background. Nothing interrupts the user's conversation. Zero tokens spent on bookkeeping in the chat window.

## Contributing

We welcome bug fixes, performance improvements, new language support, better entity disambiguation, documentation, and test coverage.

We do not accept summarization of user content, cloud storage/sync features, telemetry or analytics, features requiring API keys for core memory, or shortcuts that bypass verbatim storage.

---

The sections above are the fork's inherited mission and principles — same words as `upstream/develop:CLAUDE.md` so contributors get the same guidance regardless of which tree they're reading. What follows is fork-specific operational state.

## What This Is

TechEmpower's production fork of [MemPalace/mempalace](https://github.com/MemPalace/mempalace) — a local AI memory system. Transferred from `jphein/mempalace` to `techempower-org/mempalace` in May 2026. Drawer storage is postgres + pgvector behind a palace-daemon at `familiar.jphe.in:8085`; the legacy ChromaDB-on-katana palace has been retired (see `~/.mempalace/RETIRED`).

- **Fork**: `techempower-org/mempalace` (origin) / `MemPalace/mempalace` (upstream)
- **Version + sync state**: `cat mempalace/__init__.py` for fork version; `git log --oneline upstream/develop ^HEAD | head -5` for unmerged upstream commits. Release/landed-PR history in `FORK_CHANGELOG.md`.
- **Python**: venv at `./.venv/` (uv-managed), editable install with dev deps. Activate via `source .venv/bin/activate` or invoke binaries directly (`.venv/bin/python -m pytest`, `.venv/bin/mempalace status`).
- **Palace data**: production lives in postgres on `familiar.jphe.in`; the local `~/.mempalace/palace/` chroma store was retired on the 2026-05-14 pgvector cutover and renamed to `~/.mempalace/palace.retired-pre-pgcutover-2026-05-14/`. Daemon connection via `~/.config/palace-daemon/env` (sourced by the MCP wrapper at `~/Projects/palace-daemon/clients/mempalace-mcp-wrapper.sh`).

## Key Files

- `~/Projects/mempalace.yaml` — **do not delete**. Mining config with wing/room definitions. Regenerate with `mempalace init ~/Projects --yes` if lost.
- `~/.mempalace/config.json` — topic wings and hall keywords, customized for JP's domains (infrastructure, development, tools, creative, projects, system).
- **Palace data lives in postgres on `familiar.jphe.in`**, reached via palace-daemon at `http://familiar.jphe.in:8085`. The local `~/.mempalace/palace/` ChromaDB store was retired on the 2026-05-14 pgvector cutover (renamed to `~/.mempalace/palace.retired-pre-pgcutover-2026-05-14/`); a `~/.mempalace/RETIRED` marker refuses default-palace opens so misconfigured tools can't silently fall back to the stale local store.
- `~/.mempalace/hook_state/` — stop hook session tracking.

## Development

```bash
source .venv/bin/activate
python -m pytest tests/ -q              # full suite (benchmarks deselected)
mempalace status                         # check palace state
mempalace search "query"                 # test search
python -m mempalace.mcp_server           # run MCP server standalone
```

Ruff for linting (`ruff check`), line length 100, target Python 3.9.

## Fork-ahead state

Authoritative sources — don't duplicate inventory in this file. CLAUDE.md stays slim and architectural; in-flight state lives in the right tracker:

- **Historical record of every fork-ahead change** — [`FORK_CHANGELOG.md`](FORK_CHANGELOG.md), rendered from canonical `docs/fork-changes/` (one file per entry).
- **Open upstream PRs** — `gh pr list --repo MemPalace/mempalace --author jphein` (status table in README's "Fork change queue").
- **In-flight fork work, todos, coordination promises** — [techempower-org/mempalace issues](https://github.com/techempower-org/mempalace/issues). Anything that would feel like a broken promise if forgotten belongs here, not in scratch and not inline in CLAUDE.md.
- **Active session-scoped commitments** — `scratch/promises.md` (in-repo). Pruned aggressively; durable items migrate to issues.

Workflow for landing new fork-ahead changes lives in [Documentation maintenance](#documentation-maintenance) below.

<!-- prior inline row inventory (rows 1–39) + upstream-PR status table removed 2026-05-11; see FORK_CHANGELOG.md + gh pr list -->

## Two-Layer Memory Architecture

Claude Code has two complementary memory layers, used in tandem:

- **Auto-memory** (`~/.claude/projects/*/memory/`) — lightweight preferences, context, feedback. Manual writes only. (Anthropic's "Auto Dream" research-preview shipped late April 2026 in Claude Code `/dream` + the Managed Agents Dreams API; MemPalace deliberately stays un-consolidated and the Dreams API design ratifies the verbatim-vs-derivative axis. See `~/.claude/projects/-home-jp-Projects-memorypalace/memory/project_auto_dream.md`.)
- **MemPalace** (postgres + pgvector + AGE on `familiar.jphe.in`, reached via palace-daemon at `http://familiar.jphe.in:8085`, 300K+ drawers) — verbatim conversations, tool output, code. Write-only archive, searchable via MCP. Completeness is the feature. Wing/room layout follows the canonical 7-room taxonomy (see `palace-taxonomy` skill / `~/Projects/familiar.realm.watch/docs/superpowers/specs/2026-05-13-palace-room-taxonomy.md`).

Both systems coexist. Hook saves are scoped to MemPalace ("For THIS save, use MemPalace MCP tools only") — this is not a permanent ban on auto-memory.

## Hook Save Architecture

Two save modes, controlled by `hook_silent_save` in `~/.mempalace/config.json`:

- **Silent mode** (default, `hook_silent_save: true`): Direct Python API call to `tool_diary_write()`. Plain text, no AI involved, deterministic — save marker advances only after confirmed write. Shows `"✦ N memories woven into the palace"` as terminal notification.
- **Block mode** (legacy, `hook_silent_save: false`): Returns `{"decision": "block"}` asking the AI to call MCP tools. Non-deterministic — AI may ignore, summarize, or fail. Save marker advances before AI acts (data loss risk).

**v3.3.0 change:** Upstream hooks now return `"decision": "allow"` (background save, no AI blocking) instead of `"decision": "block"`. This aligns with our silent mode direction — the AI never needs to act on saves.

## Integration

- **Claude Code plugin**: installed at user scope via marketplace
- **MCP server**: global user scope — available in all projects
- **Stop hook**: fires every 15 messages, saves diary entry + auto-mines transcript
- **PreCompact hook**: emergency save before context compaction, auto-mines transcript, finds transcript by session_id fallback

## Compact instructions

When compacting this conversation, preserve:
- MemPalace search results and drawer IDs referenced in this session
- Active dream team agent names, assignments, worktree paths, and task status
- Any structured session state, pinboard content, or roster files
- The current wing context and palace connection state
- Specific mempalace CLI commands or search queries that produced results

## Testing

Always run `python -m pytest tests/ -x -q` after changes. Benchmark and stress tests are excluded by default (use `-m benchmark` or `-m stress` to include).

## Documentation maintenance

The fork-ahead narrative was previously hand-maintained in four places
(README's fork-change-queue table, this file's row inventory,
`FORK_CHANGELOG.md`, and `scratch/promises.md`). Drift was inevitable.
As of 2026-04-26 the **canonical source** is a manifest and every render
target is generated; the inline row inventory here was retired
2026-05-11 — see [Fork-ahead state](#fork-ahead-state) for current
pointers.

Since #473 that manifest is a **directory**, `docs/fork-changes/`, with
**one file per entry**. It was a single `docs/fork-changes.yaml` whose
`entries:` list every PR inserted at the top of, which made every PR in
a wave conflict with every other one on that file and the four artefacts
rendered from it — measured across a 10-PR wave with *zero* source
conflicts. `docs/fork-changes/README.md` documents the schema, the
ordering rule and why it is not a date sort; `scripts/fork_changes.py`
is the loader every consumer goes through.

### Workflow for new fork-ahead changes

1. Land the code change with a focused commit on `main`.
2. Add **one new file** under `docs/fork-changes/<date>-<id>.yaml`.
   Schema and a template are documented at the top of
   `scripts/fork_changes.py`. Two things matter:
   - `seq:` — one above the current maximum
     (`scripts/fork_changes.py --next-seq`). A collision with another
     open PR is harmless: separate files, deterministic tie-break.
   - `commit: HEAD` — **not** your branch sha. The squash-merge commit
     does not exist yet, and a branch sha becomes unreachable from
     `main` the moment the PR merges (#472). The merge step resolves it.
   One file per entry means concurrent PRs no longer conflict here: a
   10-PR wave on 2026-09-10/11 hit a conflict on every shared docs file
   with zero source conflicts (#473).
3. Commit **only your entry file**. Do not commit the rendered outputs
   (`FORK_CHANGELOG.md`, the README fork-queue table,
   `website/public/llms-full.txt`): every PR that did made every other
   open PR conflict on all three (#473). On a pull request `check-docs`
   runs with `FORK_DOCS_RENDER_AFTER_MERGE=1`, which proves the entries
   render without requiring the committed outputs to match.
4. Optional, locally: `FORK_DOCS_RENDER_AFTER_MERGE=1 scripts/check-docs.sh`
   (it rewrites the outputs in place: discard them before committing).

After the PR merges, `.github/workflows/render-fork-docs.yml` runs on
main: `scripts/maintain-fork-changes.py` resolves `commit: HEAD` to the
squash sha (from `fork_pr:` via the GitHub API when present, otherwise by
matching the commit subject), the renderers refresh the outputs, the bot
commits them to main, and `check-docs.sh` runs strictly on the result.

### Targets

| Target | Status |
|--------|--------|
| `FORK_CHANGELOG.md` | rendered from YAML (today) |
| README fork-change-queue table | rendered from `docs/fork-changes/` (unnumbered since #473) |
| `scratch/promises.md` (in-repo) | hand-maintained, kept short — durable items move to `techempower-org/mempalace` issues |
| techempower-org/mempalace issues | hand-filed as work surfaces |

The renderer's `--target` flag is wired to take `changelog` or `all`;
`all` is the same as `changelog` until the README/CLAUDE/promises
renderers land.

### Lint

Two CI workflows guard doc quality. `check-docs.yml` runs the semantic
checks in `scripts/check-docs.sh`:

1. the test count, **derived** from `pytest --collect-only` and reported.
   There is no committed literal to compare against: a number in README
   and CLAUDE.md meant every test-adding PR edited the same two lines
   (#473). A literal that creeps back is warned about, not failed.
2. every fork commit hash referenced in prose resolves via
   `git cat-file -e`
2b. every **entry's** `commit:` is an *ancestor* of HEAD (#472).
   Resolving is not enough — a rebase or squash rewrites the commit, the
   entry keeps the old sha, and `cat-file -e` still passes on the
   dangling object. Entries that genuinely cannot be resolved are listed
   as `<id> <sha>` pairs in `docs/fork-changes-legacy-shas.txt` and
   skipped only for that exact pair.
3. `FORK_CHANGELOG.md` matches `docs/fork-changes/` (re-render idempotent)
4. every `#NNNN` reference has an upstream state matching the doc's claim

Run `scripts/check-docs.sh` before committing any doc change. Exit
code 1 on drift.

`lint-docs.yml` (#176) runs the structural checks on every `**/*.md`
change:

- **markdownlint** — well-formed structure, configured in
  `.markdownlint.json` (permissive defaults; tune rules there before
  blanket-disabling)
- **lychee** — dead-link check across internal and external URLs,
  configured in `lychee.toml` (homelab hostnames and known-flaky
  CDNs excluded)
- **vale** — advisory prose lint on the four front-door docs (README,
  MISSION, CONTRIBUTING, SECURITY); `continue-on-error: true` so it
  reports findings without blocking PRs

