#!/usr/bin/env python3
"""Count and normalise the ``filed_at`` forms in a Postgres palace (mempalace#506).

``filed_at`` has one write convention since #506: naive local ISO (``date_window.filed_at_now``). Palaces written
before it also hold UTC values: ``...Z`` from the session manifests (the transcript's own time), warp and opencode,
and ``...+00:00`` from diary ingest and media. Reads already place both forms correctly
(``date_window.filed_at_in_window``). This script turns the stored UTC values into the convention, so a plain text
sort agrees as well.

Two verbs. Neither prints drawer text or the DSN; the DSN is read from ``MEMPALACE_POSTGRES_DSN`` in-process.

``count``
    Counts each form, in a session that is read-only (``default_transaction_read_only = on``) under a statement
    timeout. Nothing but counts is printed.

``migrate [--apply] --tz ZONE``
    A dry run unless ``--apply``: it counts what it would change and shows three before/after timestamp pairs (no
    drawer text). ``--tz`` is the zone of the palace host that wrote the naive values, ``America/Los_Angeles`` for
    the issue's palace. It is required with ``--apply``, so the zone is never guessed on a write. Each changed row
    keeps its old value under ``filed_at_before_506``, which is set once and never overwritten. An UPDATE only
    lands when ``filed_at`` still holds the value read, so a concurrent writer is never overwritten. Rows commit a
    batch at a time, so an interrupted run resumes where it stopped. A rerun finds nothing to change.

Run it only after a backup; the live run is the operator's decision.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timezone
from typing import Optional

TABLE_RE = re.compile(r"[a-z_][a-z0-9_]*")
AWARE_SQL = r"metadata->>'filed_at' ~ 'T.*([Zz]|[+-][0-9]{2}:[0-9]{2})$'"
FORMS_SQL = (
    "SELECT"
    " count(*) AS total,"
    " count(*) FILTER (WHERE NOT (metadata ? 'filed_at')) AS missing,"
    " count(*) FILTER (WHERE metadata->>'filed_at' ~ 'T.*[Zz]$') AS utc_z,"
    " count(*) FILTER (WHERE metadata->>'filed_at' ~ 'T.*[+-][0-9]{2}:[0-9]{2}$') AS utc_offset,"
    r" count(*) FILTER (WHERE metadata->>'filed_at' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}(\.[0-9]+)?$')"
    " AS naive_local"
    " FROM __TABLE__"
)  # a str.replace slot: the regexes hold {2}, which str.format would read


def _connect(dsn: str, *, read_only: bool, timeout_ms: int):
    import psycopg

    opts = f"-c statement_timeout={int(timeout_ms)}"
    if read_only:
        opts += " -c default_transaction_read_only=on"
    return psycopg.connect(dsn, options=opts)


def _table(name: str) -> str:
    if not TABLE_RE.fullmatch(name):
        raise SystemExit(f"--table must be a plain lower-case identifier, got {name!r}")
    return name


def local_naive(value: str, zone) -> Optional[str]:
    """``value`` (aware ISO) as naive ISO on ``zone``'s wall clock; ``None`` when it does not parse or is naive."""
    iso = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(zone).replace(tzinfo=None).isoformat()


def count(conn, table: str) -> dict:
    with conn.cursor() as cur:
        cur.execute(FORMS_SQL.replace("__TABLE__", table))
        names = [d.name for d in cur.description]
        row = dict(zip(names, cur.fetchone()))
    conn.rollback()
    row["other"] = (
        row["total"] - row["missing"] - row["utc_z"] - row["utc_offset"] - row["naive_local"]
    )
    return row


def migrate(conn, table: str, zone, *, apply: bool, batch: int = 500) -> dict:
    """Convert every aware ``filed_at`` in ``table`` to naive local on ``zone``. Returns counts and three samples."""
    stats = {"aware": 0, "changed": 0, "skipped_unparseable": 0, "skipped_changed_meanwhile": 0}
    samples: list[tuple[str, str]] = []
    after = ""
    while True:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT id, metadata->>'filed_at' FROM {table} WHERE {AWARE_SQL} AND id > %s ORDER BY id LIMIT %s",
                (after, batch),
            )
            rows = cur.fetchall()
        if not rows:
            break
        after = rows[-1][0]
        stats["aware"] += len(rows)
        with conn.cursor() as cur:
            for drawer_id, old in rows:
                new = local_naive(old, zone)
                if new is None:
                    stats["skipped_unparseable"] += 1
                    continue
                if len(samples) < 3:
                    samples.append((old, new))
                if not apply:
                    stats["changed"] += 1
                    continue
                cur.execute(
                    f"UPDATE {table} SET metadata = metadata || jsonb_build_object('filed_at', %s::text)"
                    " || CASE WHEN metadata ? 'filed_at_before_506' THEN '{}'::jsonb"
                    " ELSE jsonb_build_object('filed_at_before_506', %s::text) END"
                    " WHERE id = %s AND metadata->>'filed_at' = %s",
                    (new, old, drawer_id, old),
                )
                if cur.rowcount == 1:
                    stats["changed"] += 1
                else:
                    stats["skipped_changed_meanwhile"] += 1
        if apply:
            conn.commit()
        else:
            conn.rollback()
    return {**stats, "samples": samples}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("verb", choices=("count", "migrate"))
    parser.add_argument("--table", default="mempalace_drawers")
    parser.add_argument(
        "--tz", help="zone of the palace host that wrote the naive values (required with --apply)"
    )
    parser.add_argument(
        "--apply", action="store_true", help="write (default: a dry run that changes nothing)"
    )
    parser.add_argument("--batch", type=int, default=500)
    parser.add_argument("--timeout-ms", type=int, default=120_000)
    args = parser.parse_args(argv)

    dsn = os.environ.get("MEMPALACE_POSTGRES_DSN")
    if not dsn:
        print("MEMPALACE_POSTGRES_DSN is not set", file=sys.stderr)
        return 2
    table = _table(args.table)

    if args.verb == "count":
        with _connect(dsn, read_only=True, timeout_ms=args.timeout_ms) as conn:
            for key, value in count(conn, table).items():
                print(f"{key}: {value}")
        return 0

    if args.apply and not args.tz:
        print("--apply needs --tz: the zone is never guessed on a write", file=sys.stderr)
        return 2
    if args.tz:
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(args.tz)
    else:
        zone = datetime.now(timezone.utc).astimezone().tzinfo
        print(f"dry run on this host's zone ({zone}); pass --tz to name the palace host's zone")
    with _connect(dsn, read_only=not args.apply, timeout_ms=args.timeout_ms) as conn:
        result = migrate(conn, table, zone, apply=args.apply, batch=args.batch)
    mode = "APPLIED" if args.apply else "DRY RUN (nothing written; --apply --tz ZONE to write)"
    print(mode)
    for key in ("aware", "changed", "skipped_unparseable", "skipped_changed_meanwhile"):
        print(f"{key}: {result[key]}")
    for old, new in result["samples"]:
        print(f"  {old} -> {new}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
