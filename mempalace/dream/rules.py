"""Verdicts on "no-mechanism" proposals, kept beside the judge's ledger (``judged.json``) under :data:`KEY`.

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
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import inventory

KEY = "_no_mechanism_verdicts"
HIDING = ("not-a-rule", "has-mechanism")
VERDICTS = frozenset(
    {"not-a-rule", "has-mechanism", "needs-mechanism", "none-yet", "obsolete", "refused"}
)
REFUSED_NOTE = "judge locally or by a person: a cloud model refused this block, so it is never sent to one again"


def _repo(source: str) -> str:
    path = source.rsplit(":", 1)[0]
    parts = Path(path).parts
    return parts[-2] if len(parts) >= 2 else path


def entries(ledger: Optional[dict]) -> Dict[str, dict]:
    got = (ledger or {}).get(KEY)
    return got if isinstance(got, dict) else {}


def cloud_allowed(ledger: Optional[dict], block_key: str) -> bool:
    """False for a block a cloud model refused (condition 3): callers that send blocks to a cloud judge ask first."""
    e = entries(ledger).get(block_key)
    return not (isinstance(e, dict) and e.get("verdict") == "refused")


def _hides(e: dict) -> bool:
    if e.get("verdict") == "not-a-rule":
        return True
    mech = e.get("mechanism")
    return e.get("verdict") == "has-mechanism" and isinstance(mech, str) and bool(mech.strip())


def apply(proposals: List[dict], ledger: Optional[dict]) -> Tuple[List[dict], dict]:
    """(the proposals to publish, the step's report). Hides answered flags, marks refused ones, attaches other
    verdicts, and prunes (in place) every entry whose block no longer appears tonight (condition 1)."""
    known = entries(ledger)
    report: dict = {
        "hidden": 0,
        "not_a_rule": {},
        "has_mechanism": [],
        "cloud_refused": 0,
        "pruned": 0,
    }
    seen, out = set(), []
    for p in proposals:
        k = (p.get("detail") or {}).get("block_key") if p.get("kind") == "no-mechanism" else None
        e = known.get(k) if k else None
        if k:
            seen.add(k)
        if not isinstance(e, dict) or e.get("verdict") not in VERDICTS:
            out.append(p)
            continue
        lead = str((p.get("detail") or {}).get("lead", ""))
        repo = _repo((p.get("sources") or [""])[-1])
        if _hides(e):
            report["hidden"] += 1
            if e["verdict"] == "not-a-rule":
                report["not_a_rule"].setdefault(repo, []).append(lead)
            else:
                report["has_mechanism"].append(
                    {"repo": repo, "lead": lead, "mechanism": e["mechanism"]}
                )
            continue
        p = dict(p, detail=dict(p.get("detail") or {}))
        if e["verdict"] == "refused":
            report["cloud_refused"] += 1
            p["detail"]["judge"] = REFUSED_NOTE
        else:
            p["detail"]["verdict"] = e["verdict"]
            p["detail"]["verdict_by"] = str(e.get("by", "?"))
        out.append(p)
    if ledger is not None and KEY in ledger and isinstance(ledger[KEY], dict):
        for k in [k for k in ledger[KEY] if k not in seen]:
            del ledger[KEY][k]
            report["pruned"] += 1
    return out, report


def import_review(
    verdicts_path: Path, results_path: Path, day_file: Path, ledger: dict, by: str
) -> dict:
    """Load an offline review into the ledger: ``verdicts_path`` maps proposal id to its merged verdict (with
    ``source`` "path:line" and, for has-mechanism, ``mechanism_found``); ``results_path`` is the review's call log,
    read only for refusals. The block key is computed from the file as it is NOW, so a block edited since the
    review gets no verdict. Returns counts."""
    review = json.loads(verdicts_path.read_text())
    props = {p["id"]: p for p in json.loads(day_file.read_text()).get("proposals", [])}
    refused = set()
    for line in results_path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if (r.get("usage") or {}).get("stop_reason") == "refusal" and r.get("id") in props:
            refused.add(r["id"])
    book = ledger.setdefault(KEY, {})
    counts = {"stored": 0, "refused": 0, "no_block": 0, "skipped": 0}

    def key_of(source: str) -> Optional[str]:
        path, _, ln = source.rpartition(":")
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return next(
            (inventory.block_key(b) for n, _lead, b in inventory.rule_blocks(text) if str(n) == ln),
            None,
        )

    for pid in sorted(set(review) | refused):
        p = props.get(pid)
        if not p or p.get("kind") != "no-mechanism":
            counts["skipped"] += 1
            continue
        k = key_of(p["sources"][-1])
        if k is None:
            counts["no_block"] += 1
            continue
        if pid in refused and pid not in review:
            book[k] = {"verdict": "refused", "by": by}
            counts["refused"] += 1
            continue
        v = review[pid]
        verdict = v.get("verdict")
        if verdict not in VERDICTS:
            counts["skipped"] += 1
            continue
        e = {"verdict": verdict, "by": by}
        if verdict == "has-mechanism":
            mech = v.get("mechanism_found")
            if isinstance(mech, str) and mech.strip() and mech.strip().lower() != "null":
                e["mechanism"] = mech.strip()[:200]
        book[k] = e
        counts["stored"] += 1
    return counts


def main(argv=None) -> int:
    from . import nightly

    ap = argparse.ArgumentParser(prog="python -m mempalace.dream.rules")
    ap.add_argument("--verdicts", type=Path, required=True)
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument(
        "--day-file",
        type=Path,
        required=True,
        help="the night's published proposals (YYYY-MM-DD.json)",
    )
    ap.add_argument(
        "--out", type=Path, required=True, help="the dream publish dir holding judged.json"
    )
    ap.add_argument(
        "--by", required=True, help="who gave the verdicts, e.g. 'claude-opus review 2026-12-04'"
    )
    a = ap.parse_args(argv)
    lock = nightly.single_writer(a.out)
    if lock is None:
        print(f"not importing: a dream run holds {a.out / nightly.LOCK}")
        return 4
    ledger = nightly.read_json(a.out / nightly.JUDGED, {})
    counts = import_review(a.verdicts, a.results, a.day_file, ledger, a.by)
    nightly.save_verdicts(a.out, ledger)
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
