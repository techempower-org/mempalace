"""``python -m mempalace.dream inventory|contradictions|nightly …``: run a dream step."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from . import contradictions, inventory, keys, nightly, route


def _inputs(p) -> None:
    p.add_argument("--memory-root", type=Path, required=True, help="Folder of <project>/memory/")
    p.add_argument(
        "--claude-md", type=Path, action="append", default=[], help="A CLAUDE.md (repeatable)"
    )
    p.add_argument(
        "--projects-root",
        type=Path,
        action="append",
        default=[],
        help="Also every <root>/*/CLAUDE.md, one level down, worktrees skipped (repeatable)",
    )
    p.add_argument("--out", type=Path, required=True, help="Report folder (keep it private)")
    p.add_argument("--day", help="Report date (default today)")
    p.add_argument(
        "--key-file",
        type=Path,
        action="append",
        default=[],
        help="A 0600 env file to read PALACE_API_KEY / DREAM_LLM_API_KEY from when the environment lacks "
        "them (repeatable; never a systemd EnvironmentFile=)",
    )


def _claude_md(args, collapsed=None):
    paths = list(args.claude_md)
    for root in args.projects_root:
        paths += inventory.discover_claude_md(root, collapsed)
    return paths


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mempalace.dream")
    sub = ap.add_subparsers(dest="step", required=True)
    p = sub.add_parser("inventory", help="Day 1: checks that need no model")
    _inputs(p)
    p.add_argument("--threshold", type=float, default=inventory.NEAR_DUPLICATE)
    p.add_argument("--no-embed", action="store_true", help="Skip the near-duplicate check")
    c = sub.add_parser(
        "contradictions", help="Day 2: feedback memories against rules, judged by a local model"
    )
    _inputs(c)
    c.add_argument("--floor", type=float, default=contradictions.PAIR_FLOOR)
    c.add_argument("--max-pairs", type=int, default=contradictions.MAX_PAIRS)
    n = sub.add_parser(
        "nightly", help="Inventory and contradictions, published for review (dreams/v1 JSON)"
    )
    _inputs(n)
    n.add_argument("--decisions", type=Path, help="decisions.json (default: <out>/decisions.json)")
    n.add_argument("--min-available-mb", type=int, default=nightly.MIN_AVAILABLE_MB)
    n.add_argument("--no-model", action="store_true", help="Skip the contradictions pass")
    n.add_argument(
        "--route",
        action="store_true",
        help="Append each proposal that names a project under --projects-root to its "
        "scratch/dream-inbox.md, recorded in judged.json",
    )
    n.add_argument("--lanes", type=Path, help='JSON {"<project folder>": "<lane>"} for --route')
    r = sub.add_parser("routed", help="One line: dreams: N proposals routed, M acted")
    r.add_argument("--out", type=Path, required=True, help="The nightly report folder")
    args = ap.parse_args(argv)
    keys.load(getattr(args, "key_file", []))

    if args.step == "routed":
        try:
            ledger = nightly.read_json(args.out / nightly.JUDGED, {})
        except (OSError, ValueError):
            print("dreams: routing record unreadable")
            return 3
        print(route.summary(ledger))
        return 0

    if args.step == "nightly":
        # Every check before anything is created: a bad --day writes nothing at all.
        if args.day is not None:
            nightly.check_day(args.day)
        guard = nightly.memory_guard(args.min_available_mb)
        reason = guard()
        if reason:
            print(f"not starting: {reason}")
            return 4
        lanes = None
        if args.lanes is not None:
            lanes = json.loads(args.lanes.read_text(encoding="utf-8"))
            if not isinstance(lanes, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in lanes.items()
            ):
                print(f"not starting: {args.lanes} must map project folder names to lane names")
                return 2
        nightly.private_dir(args.out)
        # One writer for the whole night: the ledgers are read, extended and replaced, so two
        # overlapping runs (the timer and a manual re-run) could each drop the other's entries.
        lock = nightly.single_writer(args.out)
        if lock is None:
            print(f"not starting: another dream run holds {args.out / nightly.LOCK}")
            return 4
        # A cache: unreadable means empty (the pairs are judged again), never a failed night.
        try:
            verdicts = nightly.read_json(args.out / nightly.JUDGED, {})
        except (OSError, ValueError):
            verdicts = {}
        if not isinstance(verdicts, dict):
            verdicts = {}
        collapsed: list = []
        doc, seen = nightly.run(
            args.memory_root,
            _claude_md(args, collapsed),
            inventory.daemon_embedder(),
            None if args.no_model else contradictions.local_judge(),
            nightly.load_decisions(
                args.decisions or args.out / "decisions.json",
                first_run=not (args.out / nightly.SEEN).exists(),
            ),
            guard=guard,
            day=args.day,
            seen=nightly.read_json(args.out / nightly.SEEN, {}),
            applied=nightly.read_json(args.out / nightly.APPLIED, []),
            known=nightly.published_proposals(args.out),
            verdicts=verdicts,
            checkpoint=lambda: nightly.save_verdicts(args.out, verdicts),
            route_roots=args.projects_root if args.route else (),
            lanes=lanes,
            collapsed_clones=collapsed,
        )
        # Deferred AGE delete-through (#558): remove the queued Drawer vertices in
        # batches, at the night's quiet hour. Skips or reports; never fails the night.
        from ..kg_delete_queue import sweep_from_env

        doc["run"]["steps"]["kg_delete_sweep"] = sweep_from_env()
        path = nightly.publish(doc, args.out, seen, verdicts=verdicts)
        steps = doc["run"]["steps"]
        print(f"{len(doc['proposals'])} proposals {json.dumps(steps)} -> {path}")
        error = steps.get("contradictions", {}).get("error")
        return 3 if error else 0

    if args.step == "contradictions":
        props, stats = contradictions.contradictions(
            inventory.read_memories(args.memory_root),
            contradictions.read_rules(_claude_md(args)),
            inventory.daemon_embedder(),
            contradictions.local_judge(),
            floor=args.floor,
            cap=args.max_pairs,
        )
        out = args.out / "contradictions"
        js, md = inventory.write_report(props, out, args.day)
        js.with_suffix(".stats.json").write_text(json.dumps(stats, indent=2) + "\n")
        print(f"{len(props)} contradictions {json.dumps(stats)} -> {md}")
        return 0 if stats["error"] is None else 3

    embed = None if args.no_embed else inventory.daemon_embedder()
    proposals = inventory.run(args.memory_root, _claude_md(args), embed, args.threshold)
    js, md = inventory.write_report(proposals, args.out, args.day)
    counts = Counter(p.kind for p in proposals)
    print(f"{len(proposals)} proposals {dict(counts)} -> {md}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
