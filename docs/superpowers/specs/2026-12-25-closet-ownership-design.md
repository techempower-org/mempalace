# Closet ownership and failed writes: design

2026-12-25 · morpheus-palace · for #822, by Sen's ruling (23:3x): "Four verified regressions of the same purge semantics say the invariant was never written down."

This page states who owns which closet, what a regeneration may delete and what it must combine, and what a failed write leaves behind. #822 is implemented to it, and the acceptance suite below is its test.

## Facts this rests on

- **The write boundary keys a row.** It keys each row from the path the caller gives, before redaction, and stores the redacted form as `source_file`. A row the store already holds keeps its stored key. A key the caller passes is never taken (`backends/base.py`, `_with_source_keys`).
- **Regex closets** are written by the miner with the path as mined. So they carry the file's key `K(f)`, and their stored path is `S(f)`.
- **LLM closets** are written by regeneration with the drawers' stored path `S`. So on a redacted path they carry `K(S)`, never `K(f)`.
- **Distinct files can share one stored form.** For example, `PIN 1234 story.md` and `PIN 5678 story.md` both store as `PIN [redacted code] story.md`.
- **Legacy rows** were written before source keys and have none.

## Ownership

1. **A file owns its drawers and its regex closets by its key `K(f)`.** Keyless legacy rows under its literal path also belong to it when that path holds no redaction placeholder. A keyless row under a placeholder path belongs to an unknown file (xreview r5 on #815). A re-mine, successful or failed, deletes only what the file owns, found by `source_row_ids`.
2. **Regeneration owns every closet stored under the stored path `S` it regenerates, as main does.**
   - It groups every drawer whose stored `source_file` is `S`: every key, keyless rows included.
   - It makes one LLM call and writes one closet set for the group.
   - Two files that redact to one `S` are **combined**, never split. A keyless legacy drawer on a plain path joins its keyed siblings.
3. **Before regeneration writes for `S`, it deletes every closet stored under `S`: main's stored-path delete.** That is the closets of every file whose drawers are in the group (their regex closets are stored under `S` too), the LLM closets of `S` in any wing or room, and keyless legacy closets.
   - **Why the stored path may select here, when rule 1 forbids it for a re-mine:** the group regeneration writes covers every drawer stored under `S`. So every closet it deletes is written again from the same drawers. A re-mine rewrites one file only, so there the stored path alone would reach another file's rows.
   - **Why this is not `purge_file_closets`:** that helper serves the miner, which holds the path as mined and selects by the file's key (rule 1, CodeRabbit 5058461651 on #822). Regeneration holds only the stored path. Routing it through the key-based helper is what produced every regression found on #822: A, the numbered tail, the room move, and two files sharing one stored form.
   - **Unchanged from main:** a regeneration limited to one wing, or to a sample, deletes the closets under `S` of drawers outside its selection and does not rewrite them.

## Failed writes (`process_file` and the prepared write half)

- **Rule 4. A judged row survives.** A row holding `judged_class`, `judged_at` or `judges` is never deleted by failed-write cleanup (ruling B). Every other row of the file goes: this run's own rows by id, then the file's rows by `source_row_ids`, then the file's closets (rule 1).
- **Rule 5. The file stays eligible for a retry.** A kept row with **no** `chunk_total` gets the failed run's chunk count, so `file_already_mined` cannot read it as complete (C). A kept row that **already has** a `chunk_total` keeps it: that total belongs to the revision that wrote the row, and overwriting it could certify a different revision.

## Out of scope (rows)

- 57ff65be: the chroma rebuild purge holds a verdict only in memory across a retry (pre-existing design).
- 5059341466: if the kept-row marker read or update itself fails, a legacy row can still read as complete. That needs three independent backend failures.

## Acceptance suite

Each case is measured at main 4a64a51f and at the implementation head. Main is red where it is wrong and green where it is right; the implementation must be green on every case.

| # | Case (test) | Rule | Main |
|---|---|---|---|
| 1 | a failed prepared write removes every drawer it wrote, and its closets (`test_parallel_mine_failed_cleanup.py`) | 4 | red |
| 2 | judged rows survive a failed write, both paths | 4 | red |
| 3 | a kept judged legacy row leaves the file eligible, both paths | 5 | red |
| 4 | a kept stamped judged row keeps its own `chunk_total`, both paths | 5 | red (rules 1 and 4: main's prepared write stamps no total, and its `process_file` cleanup deletes the judged row) |
| 5 | regeneration purges a redacted path's regex closets | 3 | green |
| 6 | a shorter second regeneration leaves no numbered LLM closet behind, plain and redacted | 3 | green |
| 7 | a regeneration after a room move leaves no LLM closet of the old room, plain and redacted | 3 | green |
| 8 | two files sharing one stored form are combined, same room and other room | 2 | green |
| 9 | a keyless legacy drawer and a keyed drawer of one plain path are combined | 2 | green |
| 10 | the stored-path closet purge deletes every closet stored under `S`, whatever its key or kind, and no closet of another stored path | 3 | n/a (new helper) |

The main column was measured by running the suite at main 4a64a51f (parclean/acceptance-at-main.txt). Every red at main is a failed-write case (rules 1, 4 and 5); every regeneration case is green at main.
