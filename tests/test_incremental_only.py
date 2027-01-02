"""CLAUDE.md "Incremental only": append-only ingest; never destroy existing data to rebuild; a crash mid-operation
leaves the existing palace untouched. Two mechanisms:

1. Crash injection: a mine that raises inside upsert part-way through new files leaves every drawer that was already
   there (its id, text and metadata) as it was, and a rerun completes to exactly what one clean mine makes.
2. A source scan: the calls that drop a collection, a table or a graph appear only at the sites listed below, each
   with its reason. A new site anywhere else fails, and so does a listed site that no longer exists (the list
   cannot rot into a blanket allowance).
"""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

import chromadb
import pytest
import yaml

import mempalace.miner as miner_mod
from mempalace.miner import mine

ROOT = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------- 1. crash injection


class _Crash(RuntimeError):
    pass


class _FaultyCollection:
    """Delegates to the real collection; the upsert after the first ``ok`` ones raises. With ``delete_fails`` the
    miner's partial-file cleanup (a delete after the crash) fails too, as a dying process's would."""

    def __init__(self, real, ok, delete_fails=False):
        self._real, self._ok, self._delete_fails, self.calls = real, ok, delete_fails, 0

    def upsert(self, *args, **kwargs):
        self.calls += 1
        if self.calls > self._ok:
            raise _Crash("injected crash inside upsert")
        return self._real.upsert(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self._delete_fails and self.calls > self._ok:
            raise _Crash("injected crash inside the cleanup delete")
        return self._real.delete(*args, **kwargs)

    def delete_where_keys_absent(self, *args, **kwargs):
        # the cleanup's conditional delete is a delete too: it dies with the process the same way
        if self._delete_fails and self.calls > self._ok:
            raise _Crash("injected crash inside the cleanup delete")
        return self._real.delete_where_keys_absent(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _project(root: Path, files: dict) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    (root / "mempalace.yaml").write_text(
        yaml.dump({"wing": "incr", "rooms": [{"name": "general", "description": "General"}]})
    )


def _drawers(palace: Path) -> dict:
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    got = col.get(include=["documents", "metadatas"])
    return {i: (d, m) for i, d, m in zip(got["ids"], got["documents"], got["metadatas"])}


def _comparable(drawers: dict) -> dict:
    """id -> (text, metadata without the run's own clock fields)."""
    skip = {"filed_at", "added_at", "mined_at", "last_modified", "source_mtime"}
    return {
        i: (d, {k: v for k, v in (m or {}).items() if k not in skip})
        for i, (d, m) in drawers.items()
    }


def _body(tag: str, n: int) -> str:
    return "".join(
        f"def {tag}_{i}():\n    return '{tag} line {i} with enough words to chunk'\n\n"
        for i in range(n)
    )


OLD = {"src/a.py": _body("alpha", 60), "src/b.py": _body("beta", 60)}
NEW = {"src/c.py": _body("gamma", 90), "src/d.py": _body("delta", 90)}


@pytest.mark.parametrize(
    "ok_upserts, delete_fails",
    # sub-batches of 2, so ok_upserts=1 crashes inside the first new file after one of its batches was written
    [(0, False), (1, False), (3, False), (1, True)],
)
def test_a_crash_inside_upsert_leaves_the_existing_palace_and_a_rerun_completes(
    tmp_path, monkeypatch, ok_upserts, delete_fails
):
    project, palace = tmp_path / "project", tmp_path / "palace"
    _project(project, OLD)
    mine(str(project), str(palace))
    before = _drawers(palace)
    assert before, "fixture: the first mine wrote drawers"

    _project(project, NEW)
    real_get = miner_mod.get_collection
    faulty = []

    def get_faulty(*args, **kwargs):
        c = _FaultyCollection(real_get(*args, **kwargs), ok_upserts, delete_fails)
        faulty.append(c)
        return c

    monkeypatch.setattr(miner_mod, "get_collection", get_faulty)
    monkeypatch.setattr(miner_mod, "DRAWER_UPSERT_BATCH_SIZE", 2)
    try:
        mine(str(project), str(palace))
    except _Crash:
        pass
    monkeypatch.setattr(miner_mod, "get_collection", real_get)
    assert any(c.calls > ok_upserts for c in faulty), "the injected crash fired"

    after_crash = _drawers(palace)
    for i, row in _comparable(before).items():
        assert i in after_crash, "a drawer that existed before the crash is gone"
        assert _comparable({i: after_crash[i]})[i] == row, (
            "a drawer that existed before the crash changed"
        )

    clean_project, clean_palace = tmp_path / "clean", tmp_path / "clean_palace"
    _project(clean_project, {**OLD, **NEW})
    mine(str(clean_project), str(clean_palace))
    clean = _comparable(_drawers(clean_palace))

    def by_source(d):
        out = {}
        for _i, (text, meta) in d.items():
            src = os.path.basename(str(meta.get("source_file", "")))
            out.setdefault(src, []).append(text)
        return {k: sorted(v) for k, v in out.items()}

    crashed, whole = by_source(_comparable(after_crash)), by_source(clean)
    new_sources = {os.path.basename(p) for p in NEW}
    if ok_upserts == 1 and not delete_fails:
        # a batch of the first new file was written, then the crash: the miner's cleanup removes the partial file
        assert all(len(crashed.get(s, [])) == 0 for s in new_sources), (
            "a partial new file was left behind"
        )
    if delete_fails:
        # the cleanup died with the process: a file IS left partial, and the rerun below must still complete it
        assert any(0 < len(crashed.get(s, [])) < len(whole[s]) for s in new_sources), (
            "fixture: a file was left partial"
        )

    mine(str(project), str(palace))
    final = _comparable(_drawers(palace))

    assert by_source(final) == by_source(clean), (
        "the rerun did not complete to what one clean mine makes"
    )
    for i, row in _comparable(before).items():
        assert final[i] == row, "a drawer that existed before the crash changed in the rerun"


# --------------------------------------------------------------------------- 2. the destructive call sites

_DESTRUCTIVE_CALLS = {
    "delete_collection",
    "drop_collection",
    "drop_table",
    "delete_table",
    "clear_collection",
}
_DESTRUCTIVE_SQL = re.compile(
    r"\bDROP\s+(?:TABLE|SCHEMA|DATABASE|GRAPH)\b|\bTRUNCATE\s+(?:TABLE\b|[a-z_\"{])|\bdrop_graph\s*\("
)

# (module, enclosing function, what) -> why it may destroy. Each backend's own delete verb is the primitive; the
# callers of that primitive are what this list governs.
ALLOWED = {
    (
        "mempalace/backends/chroma.py",
        "ChromaBackend.delete_collection",
        "delete_collection",
    ): "the chroma backend's delete verb (the primitive)",
    (
        "mempalace/backends/milvus.py",
        "MilvusBackend.delete_collection",
        "drop_collection",
    ): "the milvus backend's delete verb (the primitive)",
    (
        "mempalace/backends/qdrant.py",
        "QdrantBackend.delete_collection",
        "delete_collection",
    ): "the qdrant backend's delete verb (the primitive)",
    (
        "mempalace/backends/pgvector.py",
        "PgVectorBackend.delete_collection",
        "drop_table",
    ): "the pgvector backend's delete verb (the primitive)",
    (
        "mempalace/backends/pgvector.py",
        "_PgVectorClient.drop_table",
        "sql:DROP",
    ): "the pgvector client's table drop, called only by its delete verb",
    (
        "mempalace/knowledge_graph_age.py",
        "KnowledgeGraphAGE.clear",
        "sql:DROP_GRAPH(",
    ): "drop and recreate the graph: test isolation and migrate's documented reset only",
    (
        "mempalace/repair.py",
        "_delete_collection_if_exists",
        "delete_collection",
    ): "repair's temp-collection cleanup: an explicit operator verb, never the live collection",
    (
        "mempalace/repair.py",
        "_rebuild_collection_via_temp",
        "delete_collection",
    ): "repair --rebuild: an explicit operator verb that extracts every drawer first and refuses on a short read",
}


def _sites() -> set:
    found = set()
    for path in sorted((ROOT / "mempalace").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(), rel)
        stack: list = []

        class Visitor(ast.NodeVisitor):
            def _scope(self, node):
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scope

            def visit_Call(self, node):
                f = node.func
                name = (
                    f.attr
                    if isinstance(f, ast.Attribute)
                    else (f.id if isinstance(f, ast.Name) else None)
                )
                wipe = (
                    name == "reset"
                    and isinstance(f, ast.Attribute)
                    and not node.args
                    and not node.keywords
                )
                if name in _DESTRUCTIVE_CALLS or wipe:
                    found.add((rel, ".".join(stack) or "<module>", name))
                self.generic_visit(node)

            def visit_Constant(self, node):
                if isinstance(node.value, str):
                    m = _DESTRUCTIVE_SQL.search(node.value)
                    if m:
                        found.add(
                            (
                                rel,
                                ".".join(stack) or "<module>",
                                "sql:" + m.group(0).upper().split()[0],
                            )
                        )

        Visitor().visit(tree)
    return found


def test_no_new_code_path_drops_a_collection_table_or_graph():
    new = _sites() - set(ALLOWED)
    assert not new, (
        "a new destructive call site (CLAUDE.md 'Incremental only'): "
        + "; ".join(f"{m} {fn} {w}" for m, fn, w in sorted(new))
        + ". If it is an explicit purge or repair verb, add it to ALLOWED with its reason."
    )


def test_every_listed_site_still_exists():
    gone = set(ALLOWED) - _sites()
    assert not gone, "listed sites that no longer exist: " + "; ".join(
        " ".join(s) for s in sorted(gone)
    )


def test_the_scan_sees_each_kind_of_site(tmp_path, monkeypatch):
    """Positive control: a module that drops a collection, a table, a graph and wipes a client is found."""
    pkg = tmp_path / "mempalace"
    pkg.mkdir()
    (pkg / "probe.py").write_text(
        "def rebuild(client, backend, cur):\n"
        "    backend.delete_collection('p', 'c')\n"
        "    client.reset()\n"
        "    cur.execute('DROP TABLE drawers')\n"
        "    cur.execute(\"SELECT * FROM ag_catalog.drop_graph('g', true)\")\n"
        "def harmless(var, token, text):\n"
        "    var.reset(token)\n"
        "    return text[:10]  # truncate the preview; TRUNCATE in prose is not SQL\n"
    )
    import sys

    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    got = _sites()
    assert got == {
        ("mempalace/probe.py", "rebuild", "delete_collection"),
        ("mempalace/probe.py", "rebuild", "reset"),
        ("mempalace/probe.py", "rebuild", "sql:DROP"),
        ("mempalace/probe.py", "rebuild", "sql:DROP_GRAPH("),
    }
