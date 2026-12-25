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
def seen_unchanged(self, id_sha: str, text_sha: str, tag: str) -> Optional[int]
```

The triple count from the last extraction of this exact text under this extractor tag
(model and prompt), or None. A new tag extracts again.

#### `remember`

```python
def remember(self, id_sha: str, text_sha: str, triples: int, ts: float, tag: str) -> None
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

#### `worst_case`

```python
def worst_case(self, prompt: str) -> float
```

#### `check_stop`

```python
def check_stop(self) -> None
```

Guards 1 and 2. Also used between drawers and while sleeping.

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

An attempt whose edges are written and whose completion neither committed visibly nor
failed visibly (mark_done raised, and the row could not be read back). The claim is kept, so
no other worker extracts the row, until the row reads again and the attempt is settled.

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

#### `write_triple`

```python
async def write_triple(self, t: Triple, drawer_id: str, valid_from: Optional[str], tag: str, attempt: Optional[str] = None) -> str
```

The ``plan_write`` outcome; the triple is written only for ``write``. Raises on a write failure.

#### `hold_for_retry`

```python
async def hold_for_retry(self, drawer_id: str, error: str) -> bool
```

Keep the claim and leave the row unfinished, with a reason; the claim lease (not this call)
sets when it is claimed again. False when the claim was no longer ours.

#### `take_back`

```python
async def take_back(self, t: Triple, drawer_id: str, valid_from: Optional[str], tag: str, attempt: Optional[str] = None) -> None
```

Delete one edge that ``write_triple`` wrote for this triple, drawer, extractor and attempt.
The write is a CREATE, so a retry without this would write the edge twice. Raises on a failure.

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
found; a parsed ``[]`` is a success with no triples.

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
def plan_write(t: Triple, drawer_id: str, valid_from: Optional[str], tag: str, attempt: Optional[str] = None) -> Tuple[str, Optional[dict]]
```

(outcome, add_triple kwargs). Outcomes: ``write``; ``dropped`` (the mapper calls it a code token or
junk); ``noncanonical`` (it maps only to the ``other`` bucket). Only the 39 canonical relations are
written, with the raw predicate kept as ``raw_relation_type`` when it differs. ``attempt`` names
this extraction attempt on the edge, so a take-back reaches only this attempt's edges.

### `take_back_cypher`

```python
def take_back_cypher(kwargs: dict) -> str
```

Cypher deleting ONE edge matching an ``add_triple`` write: the same entities, relation, drawer
anchor and extractor, and the write's attempt id when it has one (so an earlier identical edge
is never the one deleted). ``LIMIT 1`` so the same triple twice in one attempt is taken back
twice, once each. Raises ValueError on a value carrying the outer dollar-quote tag.

### `retry_state`

```python
def retry_state(error: Optional[str]) -> Tuple[int, int]
```

(attempts so far, edges standing over them) from a held queue row's error,
``gw:write_retry:&lt;n>:&lt;standing>``. A row without that error is a new queue generation: (0, 0).
A bare ``gw:write_retry`` (a hold written before the count rode on the row) counts as one.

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

### `rollback_cypher`

```python
def rollback_cypher(tag: str, commit: bool) -> str
```

Count (or delete) exactly the edges this runner wrote under ``tag``.

### `rollback`

```python
def rollback(dsn: str, tag: str, commit: bool) -> dict
```

Edges tagged ``tag``: counted (default), or deleted with ``commit``. Entities stay, since
other edges may share them. Queue rows are left as they are.

### `check_line`

```python
def check_line(summary: dict, pending: Optional[int], cfg: Config) -> Tuple[str, int]
```

One line for a daily check, and its status: 0 ok, 1 warn, 2 stopped by a failure.

### `cli_main`

```python
def cli_main(argv: Optional[List[str]] = None) -> int
```
