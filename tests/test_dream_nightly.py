"""The nightly dream document (dreams/v1) and how it is published (synthetic fixtures only)."""

from __future__ import annotations

import datetime as dt
import json
import os
import stat

import pytest

from mempalace.dream import nightly
from mempalace.dream.__main__ import main
from mempalace.dream.inventory import Proposal

RULES = """# Rules
- **Never push to main.** Use a branch.
- **Concise.** No fluff.
"""


def _tree(tmp_path):
    root = tmp_path / "projects"
    folder = root / "p" / "memory"
    folder.mkdir(parents=True)
    for name in ("a", "b"):
        (folder / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: d\nmetadata:\n  type: feedback\n---\nsame\n"
        )
    (folder / "MEMORY.md").write_text("- x\n" * 250)
    md = tmp_path / ".claude" / "CLAUDE.md"
    md.parent.mkdir()
    md.write_text(RULES)
    return root, md


def _embed(texts):
    return [[1.0, 0.0] for _ in texts]


def test_ids_are_stable_across_line_shifts_and_differ_by_finding():
    a = Proposal("no-mechanism", "s", ["/x/CLAUDE.md:5"], detail={"lead": "Concise."})
    moved = Proposal("no-mechanism", "other words", ["/x/CLAUDE.md:9"], detail={"lead": "Concise."})
    other = Proposal("no-mechanism", "s", ["/x/CLAUDE.md:5"], detail={"lead": "Kind."})
    pair = Proposal("near-duplicate", "s", ["/m/b.md", "/m/a.md"])
    swapped = Proposal("near-duplicate", "s", ["/m/a.md", "/m/b.md"])
    assert nightly.proposal_id(a) == nightly.proposal_id(moved)
    assert nightly.proposal_id(a) != nightly.proposal_id(other)
    assert nightly.proposal_id(pair) == nightly.proposal_id(swapped)
    assert len(nightly.proposal_id(a)) == 16


def test_the_document_has_the_agreed_shape_and_drops_decided_ids(tmp_path):
    root, md = _tree(tmp_path)
    judge = lambda r, m: {"verdict": "contradict", "why": "w"}  # noqa: E731
    doc, seen = nightly.run(
        root, [md], _embed, judge, {}, day="2026-11-12", global_dirs=[md.parent]
    )
    assert doc["schema"] == "dreams/v1" and doc["day"] == "2026-11-12"
    assert doc["applied"] == []
    kinds = [p["kind"] for p in doc["proposals"]]
    assert kinds[0] == "contradiction" and kinds[-1] == "no-mechanism"
    for p in doc["proposals"]:
        assert set(p) == {"id", "kind", "summary", "sources", "authority", "detail", "first_seen"}
        assert p["first_seen"] == "2026-11-12"
        assert all(isinstance(v, (str, int, float, bool)) for v in p["detail"].values())
    rejected = doc["proposals"][0]["id"]
    again, _ = nightly.run(
        root,
        [md],
        _embed,
        judge,
        {rejected: {"decision": "reject"}},
        day="2026-11-13",
        seen=seen,
        global_dirs=[md.parent],
    )
    assert rejected not in {p["id"] for p in again["proposals"]}
    assert again["run"]["decided_and_dropped"] == 1
    assert {p["first_seen"] for p in again["proposals"]} == {"2026-11-12"}


def test_proposals_are_cut_to_the_page_limits():
    p = {
        "id": "x",
        "kind": "no-mechanism",
        "summary": "s" * 5000,
        "sources": [f"/s{i}" for i in range(30)],
        "authority": "a",
        "detail": {**{f"k{i}": i for i in range(20)}, "nested": {"a": 1}, "none": None},
    }
    out = nightly.fit(p)
    assert len(out["summary"]) == nightly.MAX_SUMMARY
    assert len(out["sources"]) == nightly.MAX_SOURCES
    assert len(out["detail"]) == nightly.MAX_DETAIL_KEYS
    assert "nested" not in out["detail"] and "none" not in out["detail"]


def test_an_oversized_document_drops_the_lowest_priority_kinds_first(monkeypatch):
    monkeypatch.setattr(nightly, "MAX_BYTES", 6000)
    props = [
        {
            "id": str(i),
            "kind": k,
            "summary": "x" * 200,
            "sources": [],
            "authority": "",
            "detail": {},
        }
        for i, k in enumerate(["contradiction"] * 3 + ["no-mechanism"] * 40)
    ]
    doc = nightly.within_size({"run": {}, "proposals": props})
    assert len(json.dumps(doc, indent=2)) + 1 <= 6000
    assert [p["kind"] for p in doc["proposals"]][:3] == ["contradiction"] * 3
    assert doc["run"]["truncated"] > 0


def test_publish_is_private_atomic_and_prunes_only_old_day_files(tmp_path):
    out = tmp_path / "dreams"
    out.mkdir()
    old = out / "2026-10-01.json"
    old.write_text("{}")
    keep = out / "2026-11-01.json"
    keep.write_text("{}")
    decisions = out / "decisions.json"
    decisions.write_text("{}")
    doc = {"schema": "dreams/v1", "day": "2026-11-12", "proposals": []}
    path = nightly.publish(doc, out, {"abc": "2026-11-12"})
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o700
    for f in (path, out / "latest.json", out / nightly.SEEN):
        assert stat.S_IMODE(os.stat(f).st_mode) == 0o640
    assert json.loads((out / "latest.json").read_text()) == doc
    assert not old.exists() and keep.exists() and decisions.exists()
    assert not [p for p in out.iterdir() if p.name.startswith(".") and p.name != nightly.SEEN]


def test_the_memory_guard_reads_mem_available(tmp_path):
    info = tmp_path / "meminfo"
    info.write_text("MemTotal: 32000000 kB\nMemAvailable: 4000000 kB\n")
    assert "3906 MB" in nightly.memory_guard(6144, str(info))()
    info.write_text("MemAvailable: 13000000 kB\n")
    assert nightly.memory_guard(6144, str(info))() is None


def test_a_guard_stops_the_model_pass_before_the_next_call(tmp_path):
    root, md = _tree(tmp_path)
    calls = []

    def judge(r, m):
        calls.append(r)
        return {"verdict": "consistent", "why": ""}

    doc, _ = nightly.run(
        root, [md], _embed, judge, {}, guard=lambda: "low memory", global_dirs=[md.parent]
    )
    assert calls == []
    assert doc["run"]["steps"]["contradictions"]["error"] == "stopped: low memory"


def test_unreadable_decisions_fail_rather_than_re_propose(tmp_path):
    bad = tmp_path / "decisions.json"
    bad.write_text("[]")
    with pytest.raises(ValueError):
        nightly.load_decisions(bad, first_run=False)


@pytest.mark.parametrize("umask", [0o077, 0o027, 0o022, 0o002])
def test_a_first_run_creates_the_decisions_store_once_and_a_later_loss_fails(tmp_path, umask):
    # The store is created 0640 under the umask in force: never wider than 0640, and narrower under a strict umask
    # (0600 under 077 is the safer outcome). The test sets its own umask, so the tester's does not decide it.
    store = tmp_path / "d" / "decisions.json"
    old = os.umask(umask)
    try:
        assert nightly.load_decisions(store, first_run=True) == {}
    finally:
        os.umask(old)
    assert store.read_text() == "{}\n"
    mode = stat.S_IMODE(os.stat(store).st_mode)
    assert mode & ~0o640 == 0, f"{mode:04o} has bits outside 0640"
    assert mode == 0o640 & ~umask
    store.write_text('{"x": {"decision": "reject"}}')
    assert nightly.load_decisions(store, first_run=True) == {"x": {"decision": "reject"}}
    store.unlink()
    with pytest.raises(nightly.DecisionsMissing):
        nightly.load_decisions(store, first_run=False)
    store.symlink_to(tmp_path / "nowhere.json")
    with pytest.raises(nightly.DecisionsMissing):
        nightly.load_decisions(store, first_run=True)


@pytest.mark.parametrize("day", ["../decisions", "/etc/passwd", "2026-13-01", "2026-1-1", "x"])
def test_a_day_that_is_not_a_canonical_date_writes_nothing(tmp_path, day):
    out = tmp_path / "dreams"
    with pytest.raises(ValueError):
        nightly.publish({"schema": "dreams/v1", "day": day, "proposals": []}, out)
    assert not out.exists() and not (tmp_path / "decisions.json").exists()


def test_the_final_document_with_its_truncation_note_fits(monkeypatch):
    props = [
        {
            "id": str(i),
            "kind": "no-mechanism",
            "summary": "x" * 50,
            "sources": [],
            "authority": "",
            "detail": {},
        }
        for i in range(60)
    ]
    base = {"run": {}, "proposals": props}
    for limit in range(1500, 4000, 37):
        monkeypatch.setattr(nightly, "MAX_BYTES", limit)
        doc = nightly.within_size(base)
        assert len((json.dumps(doc, indent=2) + "\n").encode()) <= limit


def test_a_document_too_large_without_proposals_is_refused(monkeypatch):
    monkeypatch.setattr(nightly, "MAX_BYTES", 500)
    doc = {
        "run": {},
        "applied": [{"id": str(i), "pr": "u" * 40} for i in range(20)],
        "proposals": [],
    }
    with pytest.raises(nightly.TooLarge):
        nightly.within_size({**doc, "proposals": [{"id": "1"}]})


def test_publish_writes_the_ledger_before_latest(tmp_path, monkeypatch):
    order = []
    real = nightly._atomic_write
    monkeypatch.setattr(
        nightly,
        "_atomic_write",
        lambda path, text, mode=0o640: (order.append(path.name), real(path, text, mode)),
    )
    nightly.publish(
        {"schema": "dreams/v1", "day": "2026-11-12", "proposals": []}, tmp_path / "o", {}
    )
    assert order == [nightly.SEEN, "2026-11-12.json", "latest.json"]


def test_the_cli_does_not_start_under_the_memory_floor(tmp_path, monkeypatch, capsys):
    root, md = _tree(tmp_path)
    monkeypatch.setattr(
        nightly, "memory_guard", lambda mb: lambda: "MemAvailable 100 MB < 12288 MB"
    )
    rc = main(
        [
            "nightly",
            "--memory-root",
            str(root),
            "--claude-md",
            str(md),
            "--out",
            str(tmp_path / "o"),
        ]
    )
    assert rc == 4
    assert not (tmp_path / "o").exists()
    assert "not starting" in capsys.readouterr().out


def test_the_cli_publishes_with_the_ledgers(tmp_path, monkeypatch):
    root, md = _tree(tmp_path)
    out = tmp_path / "o"
    out.mkdir()
    (out / nightly.APPLIED).write_text(json.dumps([{"id": "x", "pr": "u", "at": "t"}]))
    monkeypatch.setattr(nightly.inventory, "daemon_embedder", lambda: _embed)
    rc = main(
        [
            "nightly",
            "--memory-root",
            str(root),
            "--claude-md",
            str(md),
            "--out",
            str(out),
            "--day",
            "2026-11-12",
            "--no-model",
            "--min-available-mb",
            "0",
        ]
    )
    assert rc == 0
    doc = json.loads((out / "2026-11-12.json").read_text())
    assert doc["applied"] == [{"id": "x", "pr": "u", "at": "t"}]
    assert doc["run"]["steps"]["contradictions"] == {"skipped": True}
    seen = json.loads((out / nightly.SEEN).read_text())
    assert set(seen) == {p["id"] for p in doc["proposals"]}
    assert dt.date.fromisoformat(doc["day"])


def test_every_proposal_in_the_document_is_inside_the_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(nightly, "MAX_SUMMARY", 40)
    root, md = _tree(tmp_path)
    doc, _ = nightly.run(root, [md], _embed, None, {}, day="2026-11-12")
    assert doc["proposals"]
    assert all(len(p["summary"]) <= 40 for p in doc["proposals"])


@pytest.mark.parametrize("day", ["../x", "", "2026-02-30"])
def test_the_cli_refuses_a_bad_day_before_creating_anything(tmp_path, day):
    root, md = _tree(tmp_path)
    out = tmp_path / "o"
    with pytest.raises(ValueError):
        main(
            [
                "nightly",
                "--memory-root",
                str(root),
                "--claude-md",
                str(md),
                "--out",
                str(out),
                "--day",
                day,
                "--min-available-mb",
                "0",
            ]
        )
    assert not out.exists()


def test_a_first_run_store_lands_in_a_private_folder(tmp_path):
    store = tmp_path / "fresh" / "decisions.json"
    old = os.umask(0o022)
    try:
        nightly.load_decisions(store, first_run=True)
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(store.parent).st_mode) == 0o700


def test_run_treats_an_empty_day_as_an_error_not_today(tmp_path):
    root, md = _tree(tmp_path)
    with pytest.raises(ValueError):
        nightly.run(root, [md], _embed, None, {}, day="")


def _linked_pair(tmp_path):
    """One memory reached through a symlinked folder, as the night before the fix proposed it."""
    real = tmp_path / "projects" / "-home-jp-Projects-x" / "memory"
    real.mkdir(parents=True)
    (real / "m.md").write_text(
        "---\nname: m\ndescription: d\nmetadata:\n  type: feedback\n---\nb\n"
    )
    link = tmp_path / "projects" / "-home-jp-srv-x"
    link.mkdir()
    (link / "memory").symlink_to("../-home-jp-Projects-x/memory")
    return {
        "id": "0154343f2d6447e0",
        "kind": "near-duplicate",
        "sources": [str(real / "m.md"), str(link / "memory" / "m.md")],
    }


def test_an_accepted_pair_that_is_one_file_is_applied_and_logged(tmp_path):
    prop = _linked_pair(tmp_path)
    dec = {
        prop["id"]: {"decision": "accept", "by": "JP", "at": "2026-11-14T03:34:26-08:00"},
        "aaaaaaaaaaaaaaaa": {"decision": "accept", "by": "JP", "at": "t"},
        "bbbbbbbbbbbbbbbb": {"decision": "reject", "by": "JP", "at": "t"},
        "cccccccccccccccc": {"decision": "accept", "by": "JP", "at": "t"},
    }
    other = {"id": "aaaaaaaaaaaaaaaa", "kind": "no-mechanism", "sources": ["x:1"]}
    old = [{"id": "zz", "result": "earlier"}]
    ledger, waiting = nightly.apply_decisions(
        dec, old, {prop["id"]: prop, other["id"]: other}, now="N"
    )
    assert ledger[0] == old[0] and len(ledger) == 2
    entry = ledger[1]
    assert entry["id"] == prop["id"] and entry["by"] == "JP" and entry["applied_at"] == "N"
    assert "nothing to merge" in entry["result"]
    assert (tmp_path / "projects" / "-home-jp-Projects-x" / "memory" / "m.md").is_file()
    assert {w["id"]: w["reason"] for w in waiting} == {
        "aaaaaaaaaaaaaaaa": "needs a lane: not mechanical",
        "cccccccccccccccc": "not in any published night",
    }
    # Applied once: a second night adds nothing.
    again, _ = nightly.apply_decisions(dec, ledger, {prop["id"]: prop}, now="M")
    assert again == ledger


def test_two_real_files_are_never_applied_mechanically(tmp_path):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("same\n")
    b.write_text("same\n")
    prop = {"id": "dddddddddddddddd", "kind": "near-duplicate", "sources": [str(a), str(b)]}
    ledger, waiting = nightly.apply_decisions(
        {prop["id"]: {"decision": "accept"}}, [], {prop["id"]: prop}
    )
    assert ledger == [] and waiting[0]["reason"] == "needs a lane: not mechanical"


def test_the_cli_applies_a_decision_from_an_earlier_night(tmp_path, monkeypatch):
    root, md = _tree(tmp_path)
    prop = _linked_pair(tmp_path / "mem")
    out = tmp_path / "o"
    out.mkdir()
    (out / "2026-11-13.json").write_text(json.dumps({"schema": "dreams/v1", "proposals": [prop]}))
    (out / "decisions.json").write_text(
        json.dumps({prop["id"]: {"decision": "accept", "by": "JP", "at": "t"}})
    )
    (out / nightly.SEEN).write_text("{}")
    monkeypatch.setattr(nightly.inventory, "daemon_embedder", lambda: _embed)
    rc = main(
        [
            "nightly",
            "--memory-root",
            str(root),
            "--claude-md",
            str(md),
            "--out",
            str(out),
            "--day",
            "2026-11-14",
            "--no-model",
            "--min-available-mb",
            "0",
        ]
    )
    assert rc == 0
    doc = json.loads((out / "latest.json").read_text())
    assert [a["id"] for a in doc["applied"]] == [prop["id"]]
    assert json.loads((out / nightly.APPLIED).read_text()) == doc["applied"]
    assert "accepted_waiting" not in doc["run"]


def test_a_judge_that_is_off_does_not_fail_the_night(tmp_path, monkeypatch):
    import urllib.error

    # A project rule and a memory saved in that project, so the pass has pairs to wait.
    proj = tmp_path / "repo"
    proj.mkdir()
    md = proj / "CLAUDE.md"
    md.write_text(RULES)
    root = tmp_path / "projects"
    folder = root / nightly.contradictions._project_key(proj.resolve()) / "memory"
    folder.mkdir(parents=True)
    (folder / "a.md").write_text(
        "---\nname: a\ndescription: d\nmetadata:\n  type: feedback\n---\nx\n"
    )
    out = tmp_path / "o"
    monkeypatch.setattr(nightly.inventory, "daemon_embedder", lambda: _embed)

    def judge():
        def j(rule, memory):
            raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

        return j

    monkeypatch.setattr(nightly.contradictions, "local_judge", judge)
    monkeypatch.setattr("mempalace.kg_delete_queue.sweep_from_env", lambda: {"skipped": "test"})
    rc = main(
        [
            "nightly",
            "--memory-root",
            str(root),
            "--claude-md",
            str(md),
            "--out",
            str(out),
            "--day",
            "2026-11-14",
            "--min-available-mb",
            "0",
        ]
    )
    con = json.loads((out / "latest.json").read_text())["run"]["steps"]["contradictions"]
    assert rc == 0 and con.get("judge") == "off" and con["error"] is None
    assert con["waiting"] == con["pairs"] > 0


def test_two_real_folders_linking_one_file_are_not_applied(tmp_path):
    shared = tmp_path / "shared.md"
    shared.write_text("x\n")
    a, b = tmp_path / "p" / "memory", tmp_path / "q" / "memory"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    (a / "m.md").symlink_to(shared)
    (b / "m.md").symlink_to(shared)
    prop = {
        "id": "eeeeeeeeeeeeeeee",
        "kind": "near-duplicate",
        "sources": [str(a / "m.md"), str(b / "m.md")],
    }
    ledger, waiting = nightly.apply_decisions(
        {prop["id"]: {"decision": "accept"}}, [], {prop["id"]: prop}
    )
    assert ledger == [] and waiting[0]["reason"] == "needs a lane: not mechanical"


def test_a_second_run_while_one_holds_the_lock_does_not_start(tmp_path, monkeypatch, capsys):
    root, md = _tree(tmp_path)
    out = tmp_path / "o"
    out.mkdir()
    held = nightly.single_writer(out)
    assert held is not None
    monkeypatch.setattr(nightly.inventory, "daemon_embedder", lambda: _embed)
    rc = main(
        [
            "nightly",
            "--memory-root",
            str(root),
            "--claude-md",
            str(md),
            "--out",
            str(out),
            "--day",
            "2026-11-14",
            "--no-model",
            "--min-available-mb",
            "0",
        ]
    )
    assert rc == 4 and "another dream run" in capsys.readouterr().out
    assert not (out / "latest.json").exists()
    held.close()
    assert nightly.single_writer(out) is not None


def test_two_entries_of_one_aliased_folder_are_not_one_file(tmp_path):
    real = tmp_path / "real" / "memory"
    real.mkdir(parents=True)
    (real / "a.md").write_text("x\n")
    (real / "b.md").symlink_to("a.md")
    (tmp_path / "alias").mkdir()
    (tmp_path / "alias" / "memory").symlink_to("../real/memory")
    srcs = [str(real / "a.md"), str(tmp_path / "alias" / "memory" / "b.md")]
    prop = {"id": "ffffffffffffffff", "kind": "near-duplicate", "sources": srcs}
    ledger, waiting = nightly.apply_decisions(
        {prop["id"]: {"decision": "accept"}}, [], {prop["id"]: prop}
    )
    assert ledger == [] and waiting[0]["id"] == prop["id"]


def test_verdicts_from_one_night_carry_into_a_night_with_the_judge_off(tmp_path, monkeypatch):
    import urllib.error

    proj = tmp_path / "repo"
    proj.mkdir()
    md = proj / "CLAUDE.md"
    md.write_text(RULES)
    root = tmp_path / "projects"
    folder = root / nightly.contradictions._project_key(proj.resolve()) / "memory"
    folder.mkdir(parents=True)
    (folder / "a.md").write_text(
        "---\nname: a\ndescription: d\nmetadata:\n  type: feedback\n---\nx\n"
    )
    out = tmp_path / "o"
    monkeypatch.setattr(nightly.inventory, "daemon_embedder", lambda: _embed)
    monkeypatch.setattr("mempalace.kg_delete_queue.sweep_from_env", lambda: {"skipped": "test"})

    def big():
        def j(rule, memory):
            return {"verdict": "contradict", "why": "says the opposite"}

        j.authority = "big (AMD cloud), unreviewed"
        return j

    def off():
        def j(rule, memory):
            raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

        return j

    args = [
        "nightly",
        "--memory-root",
        str(root),
        "--claude-md",
        str(md),
        "--out",
        str(out),
        "--min-available-mb",
        "0",
    ]
    monkeypatch.setattr(nightly.contradictions, "local_judge", big)
    assert main(args + ["--day", "2026-11-14"]) == 0
    ledger = json.loads((out / nightly.JUDGED).read_text())
    first = json.loads((out / "latest.json").read_text())
    assert ledger and {v["by"] for v in ledger.values()} == {"big (AMD cloud), unreviewed"}
    (out / nightly.JUDGED).write_text(json.dumps({**ledger, "stale": {"verdict": "unrelated"}}))
    monkeypatch.setattr(nightly.contradictions, "local_judge", off)
    assert main(args + ["--day", "2026-11-15"]) == 0
    second = json.loads((out / "latest.json").read_text())
    con = second["run"]["steps"]["contradictions"]
    # every pair answered from the ledger: the judge was never asked, so no state is claimed
    assert con["cached"] == con["pairs"] > 0 and con["judged"] == 0 and con["error"] is None
    assert "waiting" not in con and "judge" not in con

    def contradiction_ids(doc):
        return sorted(p["id"] for p in doc["proposals"] if p["kind"] == "contradiction")

    assert contradiction_ids(second) == contradiction_ids(first) != []
    assert "stale" not in json.loads((out / nightly.JUDGED).read_text())


def test_an_unreadable_verdict_ledger_is_judged_afresh_not_a_failed_night(tmp_path, monkeypatch):
    root, md = _tree(tmp_path)
    out = tmp_path / "o"
    out.mkdir(mode=0o700)
    (out / nightly.JUDGED).write_text("{not json")
    monkeypatch.setattr(nightly.inventory, "daemon_embedder", lambda: _embed)
    monkeypatch.setattr("mempalace.kg_delete_queue.sweep_from_env", lambda: {"skipped": "test"})
    monkeypatch.setattr(
        nightly.contradictions,
        "local_judge",
        lambda: lambda r, m: {"verdict": "unrelated", "why": ""},
    )
    rc = main(
        [
            "nightly",
            "--memory-root",
            str(root),
            "--claude-md",
            str(md),
            "--out",
            str(out),
            "--day",
            "2026-11-14",
            "--min-available-mb",
            "0",
        ]
    )
    assert rc == 0 and isinstance(json.loads((out / nightly.JUDGED).read_text()), dict)


def _project_tree(tmp_path, names=("a",)):
    proj = tmp_path / "repo"
    proj.mkdir()
    md = proj / "CLAUDE.md"
    md.write_text(RULES)
    root = tmp_path / "projects"
    folder = root / nightly.contradictions._project_key(proj.resolve()) / "memory"
    folder.mkdir(parents=True)
    for n in names:
        (folder / f"{n}.md").write_text(
            f"---\nname: {n}\ndescription: d{n}\nmetadata:\n  type: feedback\n---\n{n}\n"
        )
    return root, md


def _nightly_args(root, md, out, day):
    return [
        "nightly",
        "--memory-root",
        str(root),
        "--claude-md",
        str(md),
        "--out",
        str(out),
        "--day",
        day,
        "--min-available-mb",
        "0",
    ]


def test_a_run_killed_part_way_keeps_the_verdicts_it_already_had(tmp_path, monkeypatch):
    root, md = _project_tree(tmp_path, names=("a", "b"))
    out = tmp_path / "o"
    monkeypatch.setattr(nightly.inventory, "daemon_embedder", lambda: _embed)
    monkeypatch.setattr("mempalace.kg_delete_queue.sweep_from_env", lambda: {"skipped": "test"})
    calls = []

    def dies():
        def j(rule, memory):
            calls.append(memory)
            if len(calls) > 1:
                raise KeyboardInterrupt  # the process is killed mid-pass
            return {"verdict": "unrelated", "why": "w"}

        j.authority = "big (cloud), unreviewed"
        return j

    monkeypatch.setattr(nightly.contradictions, "local_judge", dies)
    with pytest.raises(KeyboardInterrupt):
        main(_nightly_args(root, md, out, "2026-11-14"))
    assert not (out / "latest.json").exists()
    kept = json.loads((out / nightly.JUDGED).read_text())
    assert len(kept) == 1 and next(iter(kept.values()))["by"] == "big (cloud), unreviewed"


def test_a_night_without_the_model_leaves_the_verdict_ledger_alone(tmp_path, monkeypatch):
    root, md = _project_tree(tmp_path)
    out = tmp_path / "o"
    out.mkdir(mode=0o700)
    ledger = {"k": {"verdict": "contradict", "why": "w", "by": "big (cloud), unreviewed"}}
    (out / nightly.JUDGED).write_text(json.dumps(ledger))
    monkeypatch.setattr(nightly.inventory, "daemon_embedder", lambda: _embed)
    monkeypatch.setattr("mempalace.kg_delete_queue.sweep_from_env", lambda: {"skipped": "test"})
    assert main(_nightly_args(root, md, out, "2026-11-14") + ["--no-model"]) == 0
    assert json.loads((out / nightly.JUDGED).read_text()) == ledger


# ---- an accepted finding is re-checked against the night (re-detection) ----------------


def _embed_by_text(texts):
    """Same vector for every text that says "same": those memories are near-duplicates."""
    return [[1.0, 0.0] if "same" in t else [0.0, 1.0] for t in texts]


def _near_duplicate(doc):
    [p] = [p for p in doc["proposals"] if p["kind"] == "near-duplicate"]
    return p


def _accept(prop, at="2026-11-12T03:00:00-08:00"):
    return {prop["id"]: {"decision": "accept", "by": "JP", "at": at}}


def test_an_accepted_near_duplicate_that_is_gone_is_applied(tmp_path):
    root, md = _tree(tmp_path)
    first, seen = nightly.run(root, [md], _embed_by_text, None, {}, day="2026-11-12")
    dup = _near_duplicate(first)
    folder = root / "p" / "memory"
    (folder / "b.md").write_text(
        "---\nname: b\ndescription: d\nmetadata:\n  type: feedback\n---\nmerged away\n"
    )
    doc, _ = nightly.run(
        root,
        [md],
        _embed_by_text,
        None,
        _accept(dup),
        day="2026-11-13",
        seen=seen,
        known={dup["id"]: dup},
    )
    [entry] = doc["applied"]
    assert entry["id"] == dup["id"] and entry["by"] == "JP" and entry["kind"] == "near-duplicate"
    assert entry["result"] == (
        f"no longer detected on 2026-11-13; the finding is gone from "
        f"{folder / 'a.md'}, {folder / 'b.md'}"
    )
    assert "accepted_waiting" not in doc["run"]
    # Applied once: the next night adds nothing and lists nothing waiting.
    again, _ = nightly.run(
        root,
        [md],
        _embed_by_text,
        None,
        _accept(dup),
        day="2026-11-14",
        applied=doc["applied"],
        known={dup["id"]: dup},
    )
    assert again["applied"] == doc["applied"] and "accepted_waiting" not in again["run"]


def test_a_still_detected_finding_names_its_files_and_whether_each_was_edited(tmp_path):
    root, md = _tree(tmp_path)
    first, _ = nightly.run(root, [md], _embed_by_text, None, {}, day="2026-11-12")
    dup = _near_duplicate(first)
    folder = root / "p" / "memory"
    accepted = dt.datetime.fromisoformat("2026-11-12T03:00:00-08:00").timestamp()
    os.utime(folder / "a.md", (accepted + 3600, accepted + 3600))  # edited after, still a duplicate
    os.utime(folder / "b.md", (accepted - 3600, accepted - 3600))
    doc, _ = nightly.run(
        root, [md], _embed_by_text, None, _accept(dup), day="2026-11-13", known={dup["id"]: dup}
    )
    assert doc["applied"] == []
    [w] = doc["run"]["accepted_waiting"]
    assert w["id"] == dup["id"] and w["kind"] == "near-duplicate"
    assert w["reason"] == (
        f"still detected in {folder / 'a.md'} (edited after acceptance; the finding persists); "
        f"{folder / 'b.md'} (not edited since acceptance)"
    )


def _contradiction_night(tmp_path, judge, decisions, known=None, day="2026-11-12"):
    root, md = (
        _tree(tmp_path)
        if not (tmp_path / "projects").exists()
        else (
            tmp_path / "projects",
            tmp_path / ".claude" / "CLAUDE.md",
        )
    )
    doc, _ = nightly.run(
        root, [md], _embed, judge, decisions, day=day, global_dirs=[md.parent], known=known
    )
    return doc


def test_a_skipped_judge_leaves_an_accepted_contradiction_waiting_unchecked(tmp_path):
    contradict = lambda r, m: {"verdict": "contradict", "why": "w"}  # noqa: E731
    first = _contradiction_night(tmp_path, contradict, {})
    con = next(p for p in first["proposals"] if p["kind"] == "contradiction")
    doc = _contradiction_night(
        tmp_path, None, _accept(con), known={con["id"]: con}, day="2026-11-13"
    )
    assert doc["applied"] == []
    waiting = {w["id"]: w["reason"] for w in doc["run"]["accepted_waiting"]}
    assert waiting[con["id"]] == "not re-checked tonight: contradiction producer incomplete"


def test_a_contradiction_the_judge_no_longer_finds_is_applied(tmp_path):
    contradict = lambda r, m: {"verdict": "contradict", "why": "w"}  # noqa: E731
    consistent = lambda r, m: {"verdict": "consistent", "why": ""}  # noqa: E731
    first = _contradiction_night(tmp_path, contradict, {})
    con = next(p for p in first["proposals"] if p["kind"] == "contradiction")
    doc = _contradiction_night(
        tmp_path, consistent, _accept(con), known={con["id"]: con}, day="2026-11-13"
    )
    assert [a["id"] for a in doc["applied"]] == [con["id"]]
    assert doc["applied"][0]["result"].startswith("no longer detected on 2026-11-13")


def test_a_judge_stopped_by_the_guard_does_not_count_as_complete():
    assert "contradiction" not in nightly.complete_kinds(
        {"contradictions": {"error": "stopped: low memory"}}
    )
    assert "contradiction" not in nightly.complete_kinds({"contradictions": {"judge": "off"}})
    assert "contradiction" not in nightly.complete_kinds({"contradictions": {"skipped": True}})
    assert "contradiction" in nightly.complete_kinds({"contradictions": {"error": None}})


def test_an_acceptance_time_that_is_not_iso_is_said_so(tmp_path):
    f = tmp_path / "m.md"
    f.write_text("x")
    dec = {"eeeeeeeeeeeeeeee": {"decision": "accept", "at": "t"}}
    detected = {"eeeeeeeeeeeeeeee": {"kind": "near-duplicate", "sources": [f"{f}:3", f"{f}:9"]}}
    _, waiting = nightly.apply_decisions(
        dec, [], {}, detected=detected, complete={"near-duplicate"}, day="2026-11-13"
    )
    assert waiting == [
        {
            "id": "eeeeeeeeeeeeeeee",
            "kind": "near-duplicate",
            "reason": f"still detected in {f} (acceptance time unknown)",
        }
    ]
