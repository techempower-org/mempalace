"""Recorded verdicts on no-mechanism flags (mempalace.dream.rules) and the clone dedupe (Sen 2026-12-04 12:0x)."""

from __future__ import annotations

import json
from pathlib import Path

from mempalace.dream import inventory, nightly, rules

MD = """# Proj

- **No SDR hardware attached.** The radio is not plugged in.
- **Never push to main.** Open a PR.
- **Always back up first.** Before a destructive step.
"""


def _flags(tmp_path: Path, text: str = MD):
    md = tmp_path / "proj" / "CLAUDE.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(text)
    out = [{"id": f"p{i}", **p.as_dict()} for i, p in enumerate(inventory.unmechanised_rules([md]))]
    return md, {p["detail"]["lead"]: p for p in out}, out


def _key(flags, lead):
    return flags[lead]["detail"]["block_key"]


def test_each_flag_carries_the_key_of_its_own_block_text(tmp_path):
    _, flags, _ = _flags(tmp_path)
    keys = {_key(flags, lead) for lead in flags}
    assert len(keys) == len(flags) == 3 and all(len(k) == 24 for k in keys)


def test_not_a_rule_hides_the_flag_and_is_listed_per_repo(tmp_path):
    _, flags, out = _flags(tmp_path)
    ledger = {
        rules.KEY: {_key(flags, "No SDR hardware attached."): {"verdict": "not-a-rule", "by": "t"}}
    }
    kept, rep = rules.apply(out, ledger)
    assert "No SDR hardware attached." not in [p["detail"]["lead"] for p in kept]
    assert rep["hidden"] == 1 and rep["not_a_rule"] == {"proj": ["No SDR hardware attached."]}


def test_a_verdict_dies_when_the_block_text_changes(tmp_path):
    _, flags, _ = _flags(tmp_path)
    ledger = {
        rules.KEY: {_key(flags, "No SDR hardware attached."): {"verdict": "not-a-rule", "by": "t"}}
    }
    _, flags2, out2 = _flags(
        tmp_path, MD.replace("The radio is not plugged in.", "Never plug the radio in.")
    )
    kept, rep = rules.apply(out2, ledger)
    assert "No SDR hardware attached." in [
        p["detail"]["lead"] for p in kept
    ]  # the edited block is flagged again
    assert rep["pruned"] == 1 and ledger[rules.KEY] == {}


def test_has_mechanism_hides_only_when_it_names_the_mechanism(tmp_path):
    _, flags, out = _flags(tmp_path)
    k = _key(flags, "Never push to main.")
    kept, rep = rules.apply(out, {rules.KEY: {k: {"verdict": "has-mechanism", "by": "t"}}})
    assert "Never push to main." in [p["detail"]["lead"] for p in kept] and rep["hidden"] == 0
    named = {
        rules.KEY: {
            k: {"verdict": "has-mechanism", "by": "t", "mechanism": "hooks/no-main-push.sh"}
        }
    }
    kept, rep = rules.apply(out, named)
    assert "Never push to main." not in [p["detail"]["lead"] for p in kept]
    assert rep["has_mechanism"] == [
        {"repo": "proj", "lead": "Never push to main.", "mechanism": "hooks/no-main-push.sh"}
    ]


def test_a_refused_block_stays_flagged_marked_and_never_cloud_allowed(tmp_path):
    _, flags, out = _flags(tmp_path)
    k = _key(flags, "Always back up first.")
    ledger = {rules.KEY: {k: {"verdict": "refused", "by": "t"}}}
    kept, rep = rules.apply(out, ledger)
    p = next(p for p in kept if p["detail"]["lead"] == "Always back up first.")
    assert p["detail"]["judge"] == rules.REFUSED_NOTE and rep["cloud_refused"] == 1
    assert rules.cloud_allowed(ledger, k) is False
    assert rules.cloud_allowed(ledger, _key(flags, "Never push to main.")) is True


def test_other_verdicts_keep_the_flag_and_say_who_judged(tmp_path):
    _, flags, out = _flags(tmp_path)
    k = _key(flags, "Never push to main.")
    kept, _ = rules.apply(
        out, {rules.KEY: {k: {"verdict": "needs-mechanism", "by": "opus review"}}}
    )
    p = next(p for p in kept if p["detail"]["lead"] == "Never push to main.")
    assert (p["detail"]["verdict"], p["detail"]["verdict_by"]) == ("needs-mechanism", "opus review")


def test_the_ledger_section_is_reserved_from_pair_pruning():
    assert rules.KEY in nightly.RESERVED


def test_a_night_hides_answered_flags_and_reports_them(tmp_path):
    root = tmp_path / "mem"
    root.mkdir()
    md, flags, _ = _flags(tmp_path)
    verdicts = {
        rules.KEY: {_key(flags, "No SDR hardware attached."): {"verdict": "not-a-rule", "by": "t"}}
    }
    doc, _ = nightly.run(
        root,
        [md],
        lambda t: [[1.0, 0.0] for _ in t],
        None,
        {},
        day="2026-12-04",
        verdicts=verdicts,
        collapsed_clones=["/x/proj-clone"],
    )
    leads = [p["detail"].get("lead") for p in doc["proposals"]]
    assert "No SDR hardware attached." not in leads and "Never push to main." in leads
    steps = doc["run"]["steps"]
    assert steps["rule_verdicts"]["not_a_rule"] == {"proj": ["No SDR hardware attached."]}
    assert steps["inventory"]["collapsed_clones"] == ["/x/proj-clone"]


def _repo(root: Path, name: str, url: str, worktree: bool = False) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "CLAUDE.md").write_text(MD)
    if worktree:
        (d / ".git").write_text("gitdir: /elsewhere\n")
    else:
        (d / ".git").mkdir()
        (d / ".git" / "config").write_text(
            f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n'
            "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
        )
    return d


def test_clones_of_one_origin_are_read_once_and_named(tmp_path):
    _repo(tmp_path, "emberburrito", "https://github.com/jphein/emberburrito")
    _repo(tmp_path, "emberburrito-lucid-hearth", "https://github.com/jphein/emberburrito")
    _repo(tmp_path, "emberburrito-wt-morpheus", "git@github.com:jphein/emberburrito.git")
    _repo(tmp_path, "other", "https://github.com/jphein/other.git")
    _repo(tmp_path, "wt", "https://github.com/jphein/other", worktree=True)
    collapsed: list = []
    got = inventory.discover_claude_md(tmp_path, collapsed)
    assert [p.parent.name for p in got] == ["emberburrito", "other"]
    assert sorted(Path(c).name for c in collapsed) == [
        "emberburrito-lucid-hearth",
        "emberburrito-wt-morpheus",
    ]


def test_origin_url_normalises_ssh_and_https(tmp_path):
    a = _repo(tmp_path, "a", "git@GitHub.com:o/r.git")
    b = _repo(tmp_path, "b", "https://user@github.com/o/r/")
    assert inventory.origin_url(a) == inventory.origin_url(b) == "github.com/o/r"


def test_import_review_keys_by_the_file_as_it_is_now(tmp_path):
    md, flags, _ = _flags(tmp_path)
    props = [
        {"id": "a", "kind": "no-mechanism", "sources": [f"{md}:3"]},
        {"id": "b", "kind": "no-mechanism", "sources": [f"{md}:4"]},
        {"id": "c", "kind": "no-mechanism", "sources": [f"{md}:5"]},
    ]
    (tmp_path / "day.json").write_text(json.dumps({"proposals": props}))
    (tmp_path / "v.json").write_text(
        json.dumps(
            {
                "a": {"verdict": "not-a-rule"},
                "b": {"verdict": "has-mechanism", "mechanism_found": "hooks/x.sh"},
            }
        )
    )
    (tmp_path / "r.jsonl").write_text(
        json.dumps({"id": "c", "read": "a", "usage": {"stop_reason": "refusal"}}) + "\n"
    )
    ledger: dict = {}
    counts = rules.import_review(
        tmp_path / "v.json", tmp_path / "r.jsonl", tmp_path / "day.json", ledger, "t"
    )
    assert counts == {"stored": 2, "refused": 1, "no_block": 0, "skipped": 0}
    book = ledger[rules.KEY]
    assert book[_key(flags, "No SDR hardware attached.")]["verdict"] == "not-a-rule"
    assert book[_key(flags, "Never push to main.")]["mechanism"] == "hooks/x.sh"
    assert book[_key(flags, "Always back up first.")]["verdict"] == "refused"
