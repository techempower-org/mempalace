# `mempalace.kg_gateway_runner`

Source: [`mempalace/kg_gateway_runner.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/kg_gateway_runner.py)

Paced, capped KG triple extraction through an OpenAI-compatible gateway.

Opt-in. Nothing here runs unless an operator installs and starts it with a full config. It sends
drawer text to the configured endpoint, which may be a hosted model, so it is for operators who
have chosen that trade. The default extraction path stays the local worker
(``kg_triple_worker``), and that path is unchanged apart from the optional ``extractor`` edge
property, which is omitted when None.

What it does: it drains ``mempalace_kg_extraction_queue``, but only rows queued at or after a
configured cutoff, newest first, so an old backlog is never claimed. Each drawer gets one chat
call, using the write-through prompt with the predicate rule closed to the canonical
vocabulary. Its triples go to AGE with the same mapping, ``valid_from`` and ``drawer:&lt;id>``
context as the local worker, plus ``extractor=&lt;tag>``.

The guards. Each is checked before every call, retries included:

  1. kill switch: the stop file exists, so release the claimed rows and exit 0;
  2. deadline: exit 0;
  3. total cap: spent + reserved + this call's worst case > the cap, so exit 0;
  4. day cap: the same per calendar day in ``DAY_TZ``, so release and sleep to the next day. A
     call counts on the day it is confirmed, right before its HTTP request starts; the request
     may reach the gateway after a local midnight that falls during connection setup. So at most
     ``CONCURRENCY`` calls, each at most its worst case, can land on the gateway's next day while
     booked on the day before. The day cap paces spend; the total cap and the gateway's own key
     budget are the money limits, and neither depends on the day;
  5. pacer: at most ``RATE_PER_MIN`` call starts in any trailing 60 s (ceiling 50), at most
     ``CONCURRENCY`` calls in flight (ceiling 2).

The spend ledger (SQLite) reserves each call's worst case before it is sent. The worst case is
every prompt byte as one input token plus ``max_tokens`` out, at the configured price. When the
response comes back, the call settles at the price applied to the response's ``usage``. A
timeout, a transport error, a 5xx or a missing ``usage`` settles at the reservation, because the
call may have been billed. The caps therefore hold with calls in flight and across restarts, within two
bounds: usage a gateway bills but does not report in the fields checked is not seen, and a call counts on the
day it was confirmed (see docs/kg-gateway-runner.md). The gateway key's own budget stays the outer cap.

A reply that does not parse as a JSON array is retried once. A second failure marks the row done
with ``error='gw:parse_failed'`` and writes no triples. Excluded drawers are never sent; they are
marked ``error='gw:excluded:&lt;reason>'``. The exclusions are skip wings, a ``secret`` judgement,
a private source path, a secret-pattern hit, and text that redaction would change.

The key is read from a file that only its owner can read. It goes into the Authorization header
and nowhere else: never into argv, logs, the ledger, or error text. Logs carry drawer
fingerprints, counts and money, never drawer text or triples.

Exit status: 0 for a deliberate stop (kill switch, deadline, total cap), 1 for repeated
transient failures (systemd may restart), 2 for bad config, 3 for an auth or request failure
from the gateway (do not restart).

## Classes

### `class ConfigError(Exception)`

### `class Config`

#### `from_env`

```python
def from_env(cls, env: Optional[Dict[str, str]] = None) -> 'Config'
```

### `class StopRun(Exception)`

A deliberate stop (kill switch, deadline, total cap): release and exit 0.

#### `__init__`

```python
def __init__(self, reason: str)
```

### `class DayCapped(Exception)`

#### `__init__`

```python
def __init__(self, until: datetime)
```

### `class Fatal(Exception)`

The gateway refused the request or the key: release and exit 3.

#### `__init__`

```python
def __init__(self, reason: str, code: int = EXIT_FATAL)
```

### `class Rejected(Exception)`

The gateway refused this one request (a 4xx that is not auth or budget): skip the drawer.

#### `__init__`

```python
def __init__(self, reason: str)
```

### `class ExcludedBeforeSend(Exception)`

The drawer failed the exclusions (or its text changed) when checked again right before a send.

#### `__init__`

```python
def __init__(self, reason: str)
```

### `class Transient(Exception)`

#### `__init__`

```python
def __init__(self, reason: str, backoff_s: float)
```

### `class Ledger`

Spend and outcome ledger. Money is the reservation until a call settles.

#### `__init__`

```python
def __init__(self, path: Path, day_tz: str)
```

#### `day_of`

```python
def day_of(self, ts: float) -> str
```

#### `next_day_start`

```python
def next_day_start(self, ts: float) -> datetime
```

#### `spent_total`

```python
def spent_total(self) -> float
```

#### `spent_day`

```python
def spent_day(self, day: str) -> float
```

#### `starts_since`

```python
def starts_since(self, ts: float, sent_only: bool = False) -> List[float]
```

Starts in the window: every reservation (admission, conservative), or only confirmed sends.

#### `mark_sent`

```python
def mark_sent(self, call_id: int, ts: float) -> None
```

The call's start is when it is sent, not when it was admitted (r2 #3), and it now counts as a
send at other calls' confirmation (r3 #1).

#### `call_day`

```python
def call_day(self, call_id: int) -> Optional[str]
```

The day a call's reservation is booked on (None when the row is gone).

#### `drop_unsent`

```python
def drop_unsent(self, call_id: int) -> None
```

A call that lost its pacer slot before the send: nothing went out, so no row (and no start) stays.
Only a reservation never marked sent and never settled is removed (r3 #2).

#### `reserve`

```python
def reserve(self, ts: float, amount: float, drawer_fp: str) -> int
```

#### `settle`

```python
def settle(self, call_id: int, cost: Optional[float], outcome: str, pin: int = 0, pout: int = 0) -> None
```

``cost=None`` keeps the reservation as the cost (the call may have been billed).

#### `record_drawer`

```python
def record_drawer(self, ts: float, drawer_fp: str, outcome: str, triples: int = 0) -> None
```

#### `seen_unchanged`

```python
def seen_unchanged(self, id_sha: str, text_sha: str, tag: str) -> Optional[Tuple[int, str]]
```

(triple count, mark of the edges left) from the last extraction of this exact text under this
extractor tag (model and prompt), or None. A new tag extracts again, and so does a record with no
mark: whether its edges are still the drawer's cannot be told.

#### `remember`

```python
def remember(self, id_sha: str, text_sha: str, triples: int, ts: float, tag: str, edges: Optional[str]) -> None
```

#### `forget_written`

```python
def forget_written(self, tag: str) -> int
```

After a committed rollback of ``tag``: drop every record made under it (zero-triple and
parse-failure records too: a drawer's record holds only its latest text, so its earlier
edges cannot be told apart), and any re-queued drawer is extracted again.

#### `set_meta`

```python
def set_meta(self, k: str, v: str) -> None
```

#### `bump_meta`

```python
def bump_meta(self, k: str, n: int) -> None
```

#### `get_meta`

```python
def get_meta(self, k: str) -> Optional[str]
```

#### `summary`

```python
def summary(self, now: float) -> dict
```

### `class Clock`

### `class Gate`

Checks every guard and reserves the call's worst case in one step (no await in between).

#### `__init__`

```python
def __init__(self, cfg: Config, ledger: Ledger, clock: Clock)
```

#### `latch`

```python
def latch(self, e: 'Fatal') -> 'Fatal'
```

Set the latch and return ``e`` for raising. The first Fatal wins, except that one the unit
must not restart after (any code but EXIT_TRANSIENT) replaces a restartable one (CR 5055280018
on #813): a stop that stays down is never masked by one that restarts.

#### `worst_case`

```python
def worst_case(self, prompt: str) -> float
```

#### `check_stop`

```python
def check_stop(self) -> None
```

The latch, then guards 1 and 2. Also used between drawers and while sleeping.

#### `try_admit`

```python
def try_admit(self, prompt: str, drawer_fp: str) -> Tuple[Optional[int], float, float]
```

(call_id, reserved, wait_s). call_id None means wait ``wait_s`` then try again.

#### `admit`

```python
async def admit(self, prompt: str, drawer_fp: str) -> Tuple[int, float]
```

#### `confirm_start`

```python
def confirm_start(self, call_id: int) -> bool
```

Right before the send, with no await between this and the request's start (r2 #3; the
request's own connection setup may still cross a local midnight, see guard 4): the kill switch and the
deadline again, and the pacer counted on confirmed sends only (r3 #1: counting other calls'
unsent reservations let two slow rechecks drop each other forever), and the day: a call admitted
before local midnight and confirmed after it is booked on the old day, which today's cap would
never count (r4 #1). True marks the call sent at now; False removes the unsent call so it is
admitted again (against today's cap).

### `class Reply`

### `class GatewayClient`

One chat call. Never logs headers, bodies or error text; status and error class only.

#### `__init__`

```python
def __init__(self, cfg: Config, key: str, http: Any = None)
```

#### `aclose`

```python
async def aclose(self) -> None
```

#### `chat`

```python
async def chat(self, messages: List[dict]) -> Tuple[int, Any]
```

### `class Claimed`

### `class Unsettled`

An attempt whose commit raised and whose row could not be read back, so whether it landed is
unknown. Either way nothing needs undoing (the edges and the completion commit together, or
neither does); the runner claims nothing until the row reads again and the attempt is settled,
and a restart needs no record of it.

### `class WriteFailed(Exception)`

An attempt's transaction failed before its commit and was rolled back: nothing was written.
Carries the exception class name only (a message can carry triple text).

### `class RolledBackDuringRun(Exception)`

The completing transaction's fence refused it: a rollback of the tag committed since this run read
its stamp, or holds the tag's lock now, or no stamp was read. The transaction was rolled back:
nothing of it was written (xreview r2 on #813).

### `class EdgesReplaced(Exception)`

The drawer's edges are not the ones this ledger's record of its text left: another writer has replaced or
deleted them since. Nothing was written; the text is extracted again.

### `class PgStore`

Queue claims and marks, drawer reads, and AGE writes, on the worker's pool and write path.

#### `__init__`

```python
def __init__(self, dsn: str, cfg: Config, worker_id: str, pool: Any = None, kg: Any = None)
```

#### `open`

```python
async def open(self) -> None
```

#### `close`

```python
async def close(self) -> None
```

#### `hold_tag`

```python
async def hold_tag(self, tag: str) -> bool
```

Take the extractor tag's advisory lock, shared, on a connection of its own, held while that
connection lives (xreview r1 on #813). Every runner on the tag takes it at its start, whatever its
host or state dir; a rollback commit takes it exclusive, so it is refused while the lock is
held. If this connection alone is lost, the lock goes with it: each completing transaction is
fenced on its own (``_check_fence``, xreview r2). False: a rollback holds it now.

#### `rollback_stamp`

```python
async def rollback_stamp(self, tag: str) -> Optional[str]
```

The database's time of the last committed rollback of ``tag`` (as text), or None: none ran, or
the table a rollback creates is absent.

#### `set_fence`

```python
def set_fence(self, tag: str, stamp: Optional[str]) -> None
```

The stamp this run read for ``tag`` at its start, after its tag lock was held.

#### `skip_unchanged`

```python
async def skip_unchanged(self, drawer_id: str, triples: int, edges: str) -> bool
```

Complete a re-queued row whose text this ledger extracted before, without a call, in one
fenced transaction: refused (RolledBackDuringRun) after a rollback this run did not see, and
not completed when the row is not this worker's claim or is marked rolled back. True: done.
Raises EdgesReplaced when the drawer's edges are not those of the mark ``edges``: this ledger
does not see what another runner, the local worker or a blank text did to them.

#### `claim`

```python
async def claim(self, limit: int) -> List[Claimed]
```

#### `fetch`

```python
async def fetch(self, drawer_id: str) -> Tuple[Optional[str], dict, Optional[str]]
```

#### `mark_done`

```python
async def mark_done(self, drawer_id: str, triples: int, error: Optional[str]) -> bool
```

True when this claim was still ours and is now complete; False when a re-mine re-queued
the row (the upsert clears ``worker_id``) or another worker owns it.

#### `mark_empty`

```python
async def mark_empty(self, drawer_id: str, error: str) -> bool
```

:meth:`mark_done` for a drawer whose text is now blank: the edges extracted from its earlier text go in
the same transaction, and stay when the claim was no longer ours.

#### `still_claimed`

```python
async def still_claimed(self, drawer_id: str) -> bool
```

#### `claim_state`

```python
async def claim_state(self, drawer_id: str) -> str
```

The row as it is now, for a completion whose outcome is unknown: ``done`` (completed under
this claim: mark_done keeps worker_id), ``ours`` (still claimed and unfinished) or ``lost``
(re-queued, another worker's, or gone). Raises when the row cannot be read.

#### `release`

```python
async def release(self, drawer_id: str) -> None
```

#### `plan`

```python
def plan(self, t: Triple, drawer_id: str, valid_from: Optional[str], tag: str) -> Tuple[str, Optional[str]]
```

The ``plan_write`` outcome, and for ``write`` the statement that writes the edge (the
worker's own, unsent). Raises ValueError on a value the literal check refuses.

#### `commit_attempt`

```python
async def commit_attempt(self, drawer_id: str, items: Sequence[str], triples: int) -> Optional[str]
```

One transaction: the rollback fence, the delete of the edges extracted from the drawer's earlier
text (whichever worker wrote them), every write, then the completion, conditional on this
worker's claim. Committed (the edges and the completion): the mark of the drawer's edges now
(``drawer_edges_mark``). None: the claim was not ours;
rolled back, nothing written. RolledBackDuringRun: the fence refused it; rolled back, nothing
written. WriteFailed: a statement failed; rolled back, nothing written (a transient failure
retries the whole transaction first). Any other exception comes from the commit itself:
whether it landed is unknown, and the row must be read.

#### `hold_for_retry`

```python
async def hold_for_retry(self, drawer_id: str, error: str) -> bool
```

Keep the claim and leave the row unfinished, with a reason; the claim lease (not this call)
sets when it is claimed again. False when the claim was no longer ours.

#### `pending`

```python
async def pending(self) -> int
```

### `class RunStats`

#### `bump`

```python
def bump(self, outcome: str, n: int = 1) -> None
```

### `class Runner`

#### `__init__`

```python
def __init__(self, cfg: Config, store: Any, client: GatewayClient, ledger: Ledger, clock: Optional[Clock] = None)
```

#### `call`

```python
async def call(self, messages: List[dict], fp: str, recheck: Optional[Callable[[], Awaitable[Optional[str]]]] = None) -> Reply
```

One guarded call: admit (guards + reservation), check the drawer again when the caller passes
``recheck`` (``process`` always does; without it the call sends the text it was given), send, settle.

``recheck`` runs after the admission (the pacer wait included) and right before the send, so a
drawer judged secret, moved to a skip wing or private path, or edited while it waited is not sent
from the text fetched earlier. It returns a reason or None; a reason, or a failure, releases the
reservation (nothing went out).

#### `process`

```python
async def process(self, row: Claimed) -> None
```

#### `run`

```python
async def run(self) -> int
```

### `class TagBusy(Exception)`

A runner on this extractor tag holds its advisory lock (any host, any state dir).

### `class LedgerBusy(Exception)`

### `class LedgerLock`

An exclusive, non-blocking lock beside the ledger, held for the writer's whole life. A
second runner on the same ledger is refused (its admissions would race this one's), and so
is ``--rollback-edges --commit`` while a runner holds it: a STOP file alone does not stop a
write already admitted, the lock is released only when the process has exited.

#### `__init__`

```python
def __init__(self, state_dir: Path)
```

#### `acquire`

```python
def acquire(self) -> 'LedgerLock'
```

#### `release`

```python
def release(self) -> None
```

#### `held_elsewhere`

```python
def held_elsewhere(self) -> bool
```

## Functions

### `vocab_prompt_template`

```python
def vocab_prompt_template() -> str
```

The write-through prompt with the predicate rule closed to the canonical relations.

### `build_messages`

```python
def build_messages(template: str, document: str) -> List[dict]
```

### `extractor_tag`

```python
def extractor_tag(model: str, template: str) -> str
```

### `fingerprint`

```python
def fingerprint(drawer_id: str) -> str
```

### `parse_reply`

```python
def parse_reply(content: str) -> Tuple[bool, List[Triple]]
```

(parsed, triples). Parsed means a JSON array (or a ``&#123;"triples": [...]}`` style object) was
found (``is_triple_reply``); a ``[]`` given as the answer is a success with no triples.

### `state_paths`

```python
def state_paths(env: Optional[Dict[str, str]] = None) -> Tuple[Path, Path]
```

``(state_dir, stop_file)`` from the environment: STOP_FILE, else STATE_DIR/STOP, else the
XDG default. The runner and ``--may-start`` (the unit's ExecCondition) share this one rule.

### `check_endpoint`

```python
def check_endpoint(endpoint: str, allow_plaintext: bool) -> None
```

The key and drawer text go only over HTTPS, or plain HTTP to a loopback host. Plain HTTP
to any other host needs ALLOW_PLAINTEXT=1, an explicit operator choice that is logged at start.

### `read_key`

```python
def read_key(path: Path) -> str
```

The key, from a regular file owned by this user and unreadable by group and others.

### `plan_write`

```python
def plan_write(t: Triple, drawer_id: str, valid_from: Optional[str], tag: str) -> Tuple[str, Optional[dict]]
```

(outcome, add_triple kwargs). Outcomes: ``write``; ``dropped`` (the mapper calls it a code token or
junk); ``noncanonical`` (it maps only to the ``other`` bucket). Only the 39 canonical relations are
written, with the raw predicate kept as ``raw_relation_type`` when it differs.

### `retry_count`

```python
def retry_count(error: Optional[str]) -> int
```

Write attempts so far, from a held queue row's error ``gw:write_retry:&lt;n>``. A row without
that error is a new queue generation: 0. A bare ``gw:write_retry`` counts as one, and the
``:&lt;n>:&lt;standing>`` form an earlier build wrote counts its ``n``.

### `exclusion`

```python
def exclusion(doc: str, meta: dict, wing: Optional[str], cfg: Config) -> Optional[str]
```

Why a drawer is not sent, or None. A reason name only, never a value. Raises
``SecretPatternsUnavailable`` when the secret patterns cannot load (fail closed).

### `clean_temporal`

```python
def clean_temporal(value: Any, lenient: bool = False) -> Optional[str]
```

A ``valid_from`` the graph's temporal contract accepts (``YYYY-MM-DD`` or
``YYYY-MM-DDTHH:MM:SSZ``), else None. ``lenient`` (the drawer's own authored time) also accepts
any ISO-8601 time: an aware one is normalised to UTC seconds, a naive one to its date.

### `tag_lock_key`

```python
def tag_lock_key(tag: str) -> int
```

The advisory lock key for an extractor tag: a signed 64-bit integer from its hash.

### `rollback_cypher`

```python
def rollback_cypher(tag: str, commit: bool) -> str
```

Count (or delete) exactly the edges written under ``tag``, and the drawers they came from: a
committed one returns one row per deleted edge (its source), so the rows count the edges and their
distinct sources the drawers (xreview r2 on #813).

### `rollback`

```python
def rollback(dsn: str, tag: str, commit: bool) -> dict
```

Edges tagged ``tag``: counted (default), or deleted with ``commit``. Entities stay, since
other edges may share them.

A commit is database-wide (xreview r1 on #813): it takes the tag's advisory lock exclusive, so it is
refused (``TagBusy``) while any runner on the tag holds it, on any host and with any state dir, or
while a runner's completing transaction holds it. A runner that lost its lock connection is not
seen here; its next completion is refused by its fence (xreview r2). In one
transaction it deletes the edges, re-queues the drawers they came from with error
``gw:rolled_back`` (which no ledger skips as unchanged), and records the time per tag in
``mempalace_kg_gateway_rollbacks`` (strictly increasing per tag: never at or before the last), so a runner whose ledger this command never touched forgets its
records under the tag when it starts.

### `check_line`

```python
def check_line(summary: dict, pending: Optional[int], cfg: Config) -> Tuple[str, int]
```

One line for a daily check, and its status: 0 ok, 1 warn, 2 stopped by a failure.

### `cli_main`

```python
def cli_main(argv: Optional[List[str]] = None) -> int
```
