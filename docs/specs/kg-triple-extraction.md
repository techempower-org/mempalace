# KG Triple Extraction — Async LLM-based Relationship Populator

> **Status:** proposed 2026-05-25
> **Owner:** JP
> **Depends on:** AGE backfill (complete), kg_writethrough (shipping), `add_triple` API (exists)
> **Updated 2026-12-16:** open questions 1, 3 and 4 decided or narrowed in techempower-org/palace-daemon#251:
> the predicate rule is the closed canonical vocabulary; a gateway runner (`mempalace-kg-gateway`,
> [kg-gateway-runner.md](../kg-gateway-runner.md)) implements this spec for a bounded window.

## Problem

The AGE knowledge graph has two layers:

| Layer | Edge type | Count | Source |
|---|---|---|---|
| Entity mentions | `(Drawer)-[:MENTIONS]->(Entity)` | 263K entities, 54K edges | Regex extractor via kg_writethrough |
| Structured triples | `(Entity)-[:RELATION]->(Entity)` | **1 fact** | Manual `kg_add` MCP calls only |

The MENTIONS layer powers graph-expanded hybrid search (Phase 3 of the
hybrid-search-taxonomy plan). The RELATION layer — typed facts like
`mempalace → depends_on → pgvector` or `JP → works_on → familiar` —
is empty. It would enable:

- Temporal entity queries ("what was JP working on in April?")
- Cross-project dependency maps ("what depends on pgvector?")
- Entity disambiguation ("which 'Max' — the person or the project?")
- Richer graph expansion in hybrid search (follow RELATION edges, not just co-mention)

## Why regex can't do this

The existing regex extractor finds entity *names* (capitalized words,
hyphenated identifiers) but can't infer *relationships* between them.
"We migrated from chromadb to pgvector" contains two entities; only an
LLM can produce `(mempalace, migrated_from, chromadb)`.

## Design: async post-write extraction

### Architecture

```
Drawer write path (existing, unchanged):
  PostgresCollection._insert_rows()
    → kg_writethrough hook
      → regex extractor → MENTIONS edges (fast, ~50ms)
      → enqueue drawer_id to extraction queue (new, ~1ms)

Async extraction worker (new):
  systemd timer or background thread
    → dequeue batch of drawer_ids
    → for each: read document, call LLM, parse triples
    → kg.add_triple() for each extracted fact
```

### Why async, not inline

Inline LLM extraction on every write would add ~2-5s per drawer to
the write path. Session mines produce dozens of drawers per hook
fire — that's minutes of blocking. The async worker decouples
extraction latency from write latency.

### Extraction queue

New postgres table:

```sql
CREATE TABLE IF NOT EXISTS mempalace_kg_extraction_queue (
    drawer_id    TEXT PRIMARY KEY,
    wing         TEXT,
    room         TEXT,
    queued_at    TIMESTAMPTZ DEFAULT NOW(),
    started_at   TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    error        TEXT
);

CREATE INDEX idx_kg_extraction_pending
  ON mempalace_kg_extraction_queue (queued_at)
  WHERE completed_at IS NULL AND started_at IS NULL;
```

The writethrough hook upserts a row on every drawer write. On conflict
it bumps `queued_at` and clears `started_at`, `completed_at`, `error`
and `worker_id`, so a re-mine **re-queues** the drawer: a row that
comes back after completion is a re-mine, not a duplicate (open
question 4). A worker claims batches with `UPDATE ... SET started_at =
NOW() WHERE started_at IS NULL ... LIMIT N RETURNING drawer_id`; since
the upsert clears `worker_id`, a worker whose claim was re-queued can
tell before it marks the row done.

### LLM extractor

Prompt template (per drawer):

```
Extract structured facts from this text as JSON triples.
Each triple: {"subject": "...", "predicate": "...", "object": "..."}

Rules:
- subject and object are entity names (people, projects, tools, concepts)
- predicate MUST be exactly one of these names: <the 39 kg_canonical_vocab.CANONICAL_RELATIONS names, in source order>. Use the closest one; if none fits, leave that fact out.
- Only extract facts explicitly stated, not inferred
- Skip meta-observations about the conversation itself
- Maximum 10 triples per text

Text:
{document}

Triples (JSON array):
```

The predicate rule is the closed canonical list (decided 2026-12-16, open question 3). The
local worker's built-in prompt (`kg_llm_extractor.PROMPT_TEMPLATE`) still carries the older
open rule and relies on the write-time canonical mapping instead; the gateway runner sends the
closed list.

**Output contract.** Both write paths parse a JSON array of `{subject, predicate, object}`, at
most 10 per drawer, validated as below, and write each edge with `confidence` 0.7 and
`context = source = drawer:<id>`. What `relation_type` holds differs by path:

- **Local worker.** With `PALACE_KG_CANONICAL_MAPPING=0` it writes the model's raw predicate
  (for example `migrated_from`). With the mapping on, it writes the mapped name, which can be the
  long-tail bucket `other`, and keeps the original as `raw_relation_type` when it differs. Its
  `valid_from` is the model's value, else the drawer's authored time, as given.
- **Gateway runner.** It refuses to start unless the mapping is on, and writes **only** the 39
  canonical names: a predicate that maps to `other` is dropped and counted
  (`dropped_noncanonical`). Its `valid_from` is the model's value only when it is a valid
  `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SSZ` (the graph's temporal contract, `sanitize_iso_temporal`),
  else the drawer's authored time normalised to that form, else none. Its edges carry
  `extractor`. A test asserts this (`tests/test_kg_gateway_runner.py`).

Model: Phi-4-mini Q4_K_M on the P102 GPU (10GB, currently idle).
~1-2s per drawer at Q4 quantization. Structured output via
`response_format: { type: "json_object" }` if the model supports it,
otherwise regex-parse the response.

### Extractor plugin slot

`MEMPALACE_KG_EXTRACTOR` already has `regex|spacy|llm|null`.
Implement the `llm` variant:

```python
# In kg_writethrough.py, extend make_writethrough_from_env:
elif extractor_name == "llm":
    from .kg_llm_extractor import make_llm_extractor
    extractor = make_llm_extractor(
        endpoint=os.environ.get("MEMPALACE_KG_LLM_ENDPOINT"),
        model=os.environ.get("MEMPALACE_KG_LLM_MODEL", "phi-4-mini"),
    )
```

But the inline extractor only produces MENTIONS. The triple extractor
is a separate hook that writes to the queue, not to AGE directly.

### Worker implementation

New module: `mempalace/kg_triple_worker.py`

```python
def run_worker(
    dsn: str,
    llm_endpoint: str,
    model: str = "phi-4-mini",
    batch_size: int = 20,
    poll_interval: int = 30,
):
    """Poll the extraction queue and process pending drawers."""
```

CLI entry point: `mempalace-kg-extract` (registered in pyproject.toml).

Systemd timer on familiar:

```ini
[Unit]
Description=KG triple extraction worker

[Service]
Type=simple
User=jp
Environment=MEMPALACE_POSTGRES_DSN=...
Environment=MEMPALACE_KG_LLM_ENDPOINT=http://localhost:11434
ExecStart=/path/to/venv/bin/mempalace-kg-extract \
    --dsn "$MEMPALACE_POSTGRES_DSN" \
    --endpoint "$MEMPALACE_KG_LLM_ENDPOINT" \
    --model phi-4-mini \
    --batch-size 20
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Runs as a long-lived process, polling every 30s. On familiar, the P102
GPU handles inference; the worker connects to the local Postgres
(Docker :5433).

### Backfill mode

For the existing 364K drawers, the worker supports a `--backfill` flag
that reads directly from `mempalace_drawers` instead of the queue,
using the same checkpoint table pattern as `backfill_age.py`:

```bash
mempalace-kg-extract --backfill --dsn "$DSN" --batch-size 50
```

Estimated time at ~2s/drawer: 364K × 2s = ~8.4 days with one worker.
Parallelizable across GPUs (P102 + GTX 970) or by wing partitioning.

### Deduplication and quality

- Same triple extracted from multiple drawers: the write path MERGEs the
  two entities but CREATEs the edge, so a repeated triple adds another edge
  (one per witnessing drawer, each with its own `context`). A
  re-extracted drawer replaces the edges it had (open question 4).
- Low-quality extractions: `confidence` field on RELATION edges. LLM
  extractions start at 0.7 (higher than regex MENTIONS at 0.5). Can
  be tuned after eval.
- Validation: reject triples where subject == object, predicate is
  empty, or either entity is a stopword.
- Temporal: if the LLM extracts a time reference ("in April 2026"),
  pass it as `valid_from` to `add_triple`.

### Observability

- `mempalace-kg-extract --status`: print queue depth, completion rate,
  error count.
- Palace-daemon endpoint: `GET /kg-extract/status` — same counters
  as `/backfill-age/status`.
- Errors written to `extraction_queue.error` column for debugging.

## Phases

| Phase | Description | Effort |
|---|---|---|
| 1 | Queue table + writethrough enqueue hook | Small — SQL + 5-line hook addition |
| 2 | LLM extractor module (`kg_llm_extractor.py`) | Medium — prompt engineering + JSON parsing |
| 3 | Worker process (`kg_triple_worker.py` + CLI) | Medium — polling loop + checkpoint + error handling |
| 4 | Backfill mode for existing 364K drawers | Small — reuse worker with different source query |
| 5 | Systemd unit on familiar + observability | Small — unit file + status endpoint |
| 6 | Eval — sample 100 drawers, human-judge triple quality | Medium — needs a scoring rubric |

## Open questions

1. **Model choice**: Phi-4-mini (3.8B, fits P102 easily) vs Phi-4
   (14B, tighter fit). Smaller model = faster throughput, but may
   produce lower-quality triples. Eval in Phase 6 decides.
   **2026-12-16:** for a bounded window (to 2027-01-06, with a spend cap), new drawers are
   extracted by a hosted model (Claude Haiku) through an OpenAI-compatible gateway. This is
   the operators' decision for that window, made 2026-12-16 in techempower-org/palace-daemon#251. It sends drawer
   text off the host, with the exclusions in kg-gateway-runner.md (checked when the drawer is fetched and
   again right before each send). The local Phi-4-mini stays this spec's default whenever a local
   extractor runs.
   - Its spend is settled from the gateway's reported token counts: tokens a gateway bills but does not
     report there are not counted.
   - Its day cap counts each call against the day it is confirmed, right before it is sent (a call
     admitted before midnight and confirmed after it is admitted again against the new day), so a
     calendar day's billed spend can exceed the cap by the calls in flight at midnight.
2. **Fan-out cap**: How many triples per drawer is reasonable? 10 cap
   in prompt, but some drawers are session transcripts with dozens of
   facts. Consider splitting long drawers before extraction.
3. **Predicate normalization**: LLMs produce varied predicates
   ("works_on", "is_working_on", "working_on"). Normalize to a
   canonical set, or let variety stand and normalize at query time?
   **Decided 2026-12-16: the canonical set.** The prompt's predicate rule is the closed list of
   `CANONICAL_RELATIONS`, and a fact that fits none is left out. The gateway runner writes only
   the canonical names; the local worker's guarantee depends on its mapping flag (see the output
   contract above). Decided 2026-12-16 in techempower-org/palace-daemon#251.
4. **Re-extraction on drawer update**: When a drawer is re-mined
   (content changes), should we invalidate its old triples and
   re-extract? Probably yes — re-queue on upsert.
   **State 2026-12-16:** the write-through does re-queue on upsert. The gateway runner keeps
   a sha of each drawer's text and skips a re-queued drawer whose text is unchanged: no call,
   no spend, counted as `skipped_unchanged`. **Decided 2026-12-28: replace.** Both write paths delete the edges extracted from the drawer's
   earlier text (`source` and `context` both `drawer:<id>`; `kg_add` refuses that pair) before
   they write the new ones. Deleted, not closed with `valid_to`: the text changed, which says nothing
   about when a fact ended, and a live session's drawer is re-mined many times, each a further set of
   closed edges. The delete, the new edges and the row's completion are one transaction in both paths, so
   a failed write keeps the old edges; the local worker tries such a row three times and then completes it with
   the error. A failed model call, or a reply that is cut off, keeps the old edges too. The delete finds its rows through
   `idx_relation_context`, which either worker builds when it starts, with `CREATE INDEX CONCURRENTLY`:
   edges are written meanwhile, and that start waits for the build. An invalid index left by a build
   that was cut off is dropped and built again at the next start.

   Edges appended before this change stay until their drawer is next re-mined with changed text. An edge
   with no `context` at all is never matched, so it stays: its `source` alone does not say that an
   extractor wrote it.

## Success criteria

1. Queue table exists, writethrough enqueues on every new drawer write.
2. Worker extracts triples from queued drawers at >10 drawers/min.
3. After 1000 drawers processed, `kg_stats` shows >500 RELATION edges.
4. Hybrid search with `--mode hybrid` returns results that leverage
   RELATION edges (visible in `include_trace` output).
5. Backfill processes existing palace at sustainable rate without
   impacting daemon latency.
