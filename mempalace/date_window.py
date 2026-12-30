"""Shared date-window parsing for read-path filters.

``list_drawers`` (#1128) and ``search`` (#463) accept the same optional
``since``/``before`` bounds and compare them against drawer ``filed_at``
metadata. The parsing and window semantics live here — a side-effect-free
module — so ``searcher`` can use them without importing ``mcp_server``
(whose import installs MCP stdio protection) and ``mcp_server`` keeps its
existing behavior by aliasing these functions.

Semantics (issue spec, #1128):
* ``since`` is inclusive, ``before`` is exclusive: ``[since, before)``.
* Comparison is wall-clock and timezone-naive. ``filed_at`` has one write
  convention, naive local ISO (``filed_at_now()`` / ``to_filed_at()``,
  #506). Older palaces also hold UTC values (``...Z``, ``...+00:00``) from
  writers that used UTC before #506: such a value is read as the instant it
  names, converted to this host's local wall clock, so it falls in the same
  window as a local value for the same moment. A bound's own offset is still
  dropped (its wall-clock fields are matched), as before.
* A drawer whose ``filed_at`` is missing or unparseable is EXCLUDED
  whenever a bound is active — a date-filtered result must never
  silently include rows of unknown age.
"""

from datetime import datetime
from typing import Optional


def filed_at_now() -> str:
    """The ``filed_at`` write convention (#506): this host's local wall clock, naive ISO."""
    return datetime.now().isoformat()


def to_filed_at(value) -> str:
    """An external timestamp (a transcript's, a source's) in the ``filed_at`` convention.

    An aware value (``Z`` or an offset) becomes this host's local wall clock, naive; a naive value is kept as
    written. A value that is empty or does not parse is returned unchanged: the window then excludes it, as it
    excludes any ``filed_at`` it cannot read.
    """
    if not isinstance(value, str) or not value.strip():
        return value
    try:
        parsed = _parse_iso(value.strip(), "filed_at", keep_zone=True)
    except ValueError:
        return value
    if parsed is None or parsed.tzinfo is None:
        return value
    return parsed.astimezone().replace(tzinfo=None).isoformat()


def _parse_iso(value: str, field_name: str, *, keep_zone: bool) -> Optional[datetime]:
    # datetime.fromisoformat before Python 3.11 rejects a trailing "Z" (Zulu),
    # and appending "+00:00" would break a date-only value on 3.9/3.10
    # ("2026-04-01+00:00" is rejected there). A bound drops any offset for
    # wall-clock comparison, so for it a trailing Z is just stripped. A
    # filed_at keeps its zone (keep_zone): a date-time with Z is UTC.
    if value.endswith(("Z", "z")):
        iso = value[:-1] + "+00:00" if keep_zone and "T" in value else value[:-1]
    else:
        iso = value
    try:
        return datetime.fromisoformat(iso)
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be an ISO date string "
            f"(e.g. '2026-04-01' or '2026-04-01T09:30:00'), got {value!r}"
        ) from exc


def parse_date_bound(value: Optional[str] = None, field_name: str = "date") -> Optional[datetime]:
    """Parse an optional ISO-8601 date/datetime filter bound.

    Accepts a date (``"2026-04-01"``), a naive timestamp
    (``"2026-04-01T09:30:00"``), or one carrying a ``Z``/``+HH:MM`` offset.
    Returns a naive ``datetime`` for wall-clock
    comparison against drawer ``filed_at`` values, which are stored as naive
    local ISO strings (``datetime.now().isoformat()``). Any timezone offset on
    the input is dropped so an aware bound never raises a ``TypeError`` against
    a naive ``filed_at``. Comparison is therefore wall-clock, which is what the
    local-first single-machine model wants; an offset bound is matched on its
    wall-clock fields, not its absolute instant, so a bound whose offset differs
    from the zone ``filed_at`` was recorded in is matched by clock time.
    The accepted grammar is a date, an ISO timestamp (optionally fractional),
    and an optional ``Z``/``±HH:MM`` offset; other ISO 8601 forms (basic format,
    week dates) are outside the contract and are rejected on the Python 3.9 floor
    even where a newer ``fromisoformat`` would accept them.
    Blank / whitespace-only means "no filter" (``None``).
    Raises ``ValueError`` on an unparseable value so the caller can surface a
    clear error, mirroring the wing/room sanitizers.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be an ISO date string")
    value = value.strip()
    if not value:
        return None
    parsed = _parse_iso(value, field_name, keep_zone=False)
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def parse_window(since: Optional[str] = None, before: Optional[str] = None):
    """Parse a ``[since, before)`` pair, rejecting an inverted window.

    Returns ``(since_dt, before_dt)`` — either side ``None`` when absent.
    Raises ``ValueError`` (naming the offending field or the inversion) so
    callers surface the same message everywhere a window is accepted.
    """
    since_dt = parse_date_bound(since, "since")
    before_dt = parse_date_bound(before, "before")
    if since_dt is not None and before_dt is not None and since_dt >= before_dt:
        raise ValueError(f"since ({since!r}) must be earlier than before ({before!r})")
    return since_dt, before_dt


def filed_at_in_window(
    filed_at, since_dt: Optional[datetime], before_dt: Optional[datetime]
) -> bool:
    """True if a drawer's ``filed_at`` falls in ``[since, before)``.

    ``since`` is inclusive and ``before`` is exclusive, matching the issue spec.
    A naive ``filed_at`` (the convention) is compared as written. A UTC or
    offset one, written before #506, is converted to this host's local wall
    clock first, so it lands where a local value for the same instant does
    (#506: 5,474 production drawers sat up to 8 h out of place). A drawer whose
    ``filed_at`` is missing or unparseable cannot be confirmed in-window, so it
    is EXCLUDED whenever a bound is active — a date-filtered listing must never
    silently include rows of unknown age.
    """
    if not isinstance(filed_at, str) or not filed_at.strip():
        return False
    try:
        filed_dt = _parse_iso(filed_at.strip(), "filed_at", keep_zone=True)
    except ValueError:
        return False
    if filed_dt.tzinfo is not None:
        filed_dt = filed_dt.astimezone().replace(tzinfo=None)
    if since_dt is not None and filed_dt < since_dt:
        return False
    if before_dt is not None and filed_dt >= before_dt:
        return False
    return True
