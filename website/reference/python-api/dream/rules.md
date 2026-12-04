# `mempalace.dream.rules`

Source: [`mempalace/dream/rules.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/dream/rules.py)

Verdicts on "no-mechanism" proposals, kept beside the judge's ledger (``judged.json``) under :data:`KEY`.

The inventory flags a CLAUDE.md block as a rule with no mechanism by its words alone, and about half of those
flags are wrong (the 2026-12-04 Opus review: 104 of 302 were not rules, 31 already named a mechanism). A
verdict recorded here answers a flag until the block's text changes (Sen 2026-12-04 12:0x, three conditions):

1. A verdict is keyed by :func:`mempalace.dream.inventory.block_key`, a digest of the block's own text. An edited
   block has a new key, so its old verdict no longer matches and is pruned the next night: it dies with the text.
2. ``has-mechanism`` hides a flag only when it names the mechanism it saw (a file or unit), so a reader can
   check it; ``not-a-rule`` hides a flag and is listed per repo in the night's report for a human skim.
3. ``refused`` (a cloud model declined to read the block) never hides the flag, marks it for the local judge or
   a person, and :func:`cloud_allowed` is False for it: the block is never sent to a cloud model again.

Any other verdict (``needs-mechanism``, ``none-yet``, ``obsolete``) keeps the flag and is attached to it.

## Functions

### `entries`

```python
def entries(ledger: Optional[dict]) -> Dict[str, dict]
```

### `cloud_allowed`

```python
def cloud_allowed(ledger: Optional[dict], block_key: str) -> bool
```

False for a block a cloud model refused (condition 3): callers that send blocks to a cloud judge ask first.

### `apply`

```python
def apply(proposals: List[dict], ledger: Optional[dict]) -> Tuple[List[dict], dict]
```

(the proposals to publish, the step's report). Hides answered flags, marks refused ones, attaches other
verdicts, and prunes (in place) every entry whose block no longer appears tonight (condition 1).

### `import_review`

```python
def import_review(verdicts_path: Path, results_path: Path, day_file: Path, ledger: dict, by: str) -> dict
```

Load an offline review into the ledger: ``verdicts_path`` maps proposal id to its merged verdict (with
``source`` "path:line" and, for has-mechanism, ``mechanism_found``); ``results_path`` is the review's call log,
read only for refusals. The block key is computed from the file as it is NOW, so a block edited since the
review gets no verdict. Returns counts.

### `main`

```python
def main(argv = None) -> int
```
