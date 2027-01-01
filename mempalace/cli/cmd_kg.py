# Fragment of mempalace.cli — executed into the package namespace.
# `mempalace kg normalize`: closed predicate vocabulary (mempalace/kg_normalize.py).


def cmd_kg_maintenance(args):
    from ..kg_normalize import (
        DEFAULT_VOCABULARY,
        apply_normalize,
        load_normalize_plan,
        normalize_plan_path,
        off_vocabulary_facts,
        plan_normalize,
        save_normalize_plan,
    )
    from ..knowledge_graph import KnowledgeGraph
    from ..palace_audit import resolve_kg_path

    action = getattr(args, "kg_action", None)
    if action != "normalize":
        print("usage: mempalace kg normalize [--vocabulary a,b,c] [--yes]")
        sys.exit(2)
    explicit = bool(getattr(args, "palace", None))
    palace_path = os.path.expanduser(args.palace) if explicit else MempalaceConfig().palace_path
    config = MempalaceConfig(palace_path=palace_path)
    raw = getattr(args, "vocabulary", None)
    vocabulary = (
        tuple(v.strip().lower() for v in raw.split(",") if v.strip()) if raw else DEFAULT_VOCABULARY
    )
    kg_path = resolve_kg_path(palace_path, explicit=explicit)
    if not os.path.isfile(kg_path):
        print(f"  No knowledge graph at {kg_path}.")
        sys.exit(1)
    kg = KnowledgeGraph(db_path=kg_path)

    if not getattr(args, "yes", False):
        facts = off_vocabulary_facts(kg, vocabulary)
        print(f"  {len(facts)} open facts use a predicate outside: {', '.join(vocabulary)}")
        if not facts:
            return
        provider = _rooms_llm_provider(args)
        try:
            plan = plan_normalize(facts, provider, vocabulary)
        except (ValueError, LLMError) as exc:
            print(f"  Proposal failed: {exc}")
            sys.exit(1)
        path = save_normalize_plan(config, plan)
        for row in plan["facts"]:
            print(
                f"    {row['subject']} | {row['old_predicate']} -> {row['predicate']} | {row['object']}"
            )
        if plan["rejected"]:
            print(
                f"  {plan['rejected']} fact(s) got no usable rewrite; add them to the plan by hand."
            )
        print(f"\n  Plan saved to {path}. Edit it, then re-run with --yes to apply.")
        return

    try:
        plan = load_normalize_plan(config)
    except FileNotFoundError:
        print(f"  No plan at {normalize_plan_path(config)}. Run without --yes first.")
        sys.exit(1)
    except ValueError as exc:
        print(f"  Plan is invalid: {exc}")
        sys.exit(1)
    # The same cross-process writer lock the other repair commands hold: the
    # graph's own lock is process-local, and a running hub or another CLI
    # must not interleave fact writes with the rewrites.
    with _repair_lock(config.palace_path):
        result = apply_normalize(kg, plan)
    print(
        f"  Rewrote {result['applied']} fact(s) at {result['boundary']}; "
        f"{result['skipped']} unchanged, {result['stale']} no longer open (left alone). "
        "Old wordings remain valid before that instant."
    )


def cmd_kg_dedup(args):
    """``mempalace kg dedup``: merge Drawer vertices of the Postgres/AGE graph that share an id.

    A dry run unless ``--yes``. Exit 0 when it ran and nothing keeps the unique index off (a dry run always exits
    0), 1 when copies that differ or a half-built index do, 2 without a Postgres DSN or a graph, 3 when writers
    kept the tables busy for the whole ``--wait``.
    """
    from ..kg_dedup import DedupBusy, dedup_drawers

    want_json = _resolve_tool_format(args) == "json"
    palace = getattr(args, "palace", None)
    config = (
        MempalaceConfig(palace_path=os.path.expanduser(palace)) if palace else MempalaceConfig()
    )
    dsn = config.postgres_dsn
    if not dsn:
        print(
            "  kg dedup works on the Postgres graph: set MEMPALACE_POSTGRES_DSN or postgres_dsn.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    apply = bool(getattr(args, "yes", False))
    try:
        out = dedup_drawers(dsn, apply=apply, wait_s=args.wait)
    except DedupBusy as exc:
        print(f"  busy: {exc}", file=sys.stderr)
        raise SystemExit(3)
    if want_json:
        _emit_json(out)
    elif out["state"] != "ok":
        print("  No knowledge graph with drawers in this database.")
    else:
        does = "merged" if apply else "would merge"
        print(f"  {out['ids']} duplicated drawer id(s): {does} {out['vertices']} extra vertices;")
        print(
            f"  {out['edges_moved']} edge(s) move to the kept vertex, "
            f"{out['edges_dropped']} it already has are dropped."
        )
        if out["conflicts"]:
            shown = ", ".join(out["conflicts"][:20])
            more = len(out["conflicts"]) - 20
            print(
                f"  {len(out['conflicts'])} id(s) left alone, their copies have different properties: "
                f"{shown}{f' and {more} more' if more > 0 else ''}"
            )
        print(f"  Unique index: {out['index']}.")
        if out["index"] == "invalid":
            print("  A concurrent build of it failed: drop it, then run this again.")
        if not apply and (out["vertices"] or out["index"] == "missing"):
            print("  Nothing was changed. Run again with --yes to apply.")
    if out["state"] != "ok":
        raise SystemExit(2)
    if apply and out["index"] not in ("present", "built"):
        raise SystemExit(1)
