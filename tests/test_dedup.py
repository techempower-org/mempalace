"""Tests for mempalace.dedup — near-duplicate drawer detection and removal."""

from unittest.mock import MagicMock, patch

import pytest

from mempalace import dedup


# ── get_source_groups ─────────────────────────────────────────────────


def test_get_source_groups_aborts_on_hnsw_divergence():
    """count() on a diverged HNSW segment can hard-crash the process
    (#1222); get_source_groups must not call it when hnsw_capacity_status
    reports divergence for the caller-supplied palace_path (#92). Omitting
    palace_path (as every existing test above does) skips the check
    entirely -- this only fires when a real caller passes one."""
    col = MagicMock()
    with patch(
        "mempalace.backends.chroma.hnsw_capacity_status",
        return_value={"diverged": True, "message": "test divergence"},
    ):
        groups = dedup.get_source_groups(col, palace_path="/fake/palace")
    assert groups == {}
    col.count.assert_not_called()


def test_get_source_groups_basic():
    col = MagicMock()
    col.count.return_value = 5
    col.get.side_effect = [
        {
            "ids": ["d1", "d2", "d3", "d4", "d5"],
            "metadatas": [
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
            ],
        },
        {"ids": []},
    ]
    groups = dedup.get_source_groups(col, min_count=5)
    assert "a.txt" in groups
    assert len(groups["a.txt"]) == 5


def test_get_source_groups_below_min():
    col = MagicMock()
    col.count.return_value = 2
    col.get.side_effect = [
        {
            "ids": ["d1", "d2"],
            "metadatas": [
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
            ],
        },
        {"ids": []},
    ]
    groups = dedup.get_source_groups(col, min_count=5)
    assert len(groups) == 0


def test_get_source_groups_source_filter():
    col = MagicMock()
    col.count.return_value = 6
    col.get.side_effect = [
        {
            "ids": ["d1", "d2", "d3", "d4", "d5", "d6"],
            "metadatas": [
                {"source_file": "project_a.txt"},
                {"source_file": "project_a.txt"},
                {"source_file": "project_a.txt"},
                {"source_file": "project_a.txt"},
                {"source_file": "project_a.txt"},
                {"source_file": "other.txt"},
            ],
        },
        {"ids": []},
    ]
    groups = dedup.get_source_groups(col, min_count=5, source_pattern="project_a")
    assert "project_a.txt" in groups
    assert "other.txt" not in groups


def test_get_source_groups_wing_filter():
    col = MagicMock()
    col.count.return_value = 5
    col.get.side_effect = [
        {
            "ids": ["d1", "d2", "d3", "d4", "d5"],
            "metadatas": [
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
            ],
        },
        {"ids": []},
    ]
    dedup.get_source_groups(col, min_count=5, wing="my_wing")
    # Verify where filter was passed
    first_call = col.get.call_args_list[0]
    assert first_call.kwargs.get("where") == {"wing": "my_wing"}


def test_get_source_groups_missing_source_file():
    col = MagicMock()
    col.count.return_value = 5
    col.get.side_effect = [
        {
            "ids": ["d1", "d2", "d3", "d4", "d5"],
            "metadatas": [{}, {}, {}, {}, {}],
        },
        {"ids": []},
    ]
    groups = dedup.get_source_groups(col, min_count=5)
    assert "unknown" in groups


# ── dedup_source_group ────────────────────────────────────────────────


def test_dedup_source_group_all_unique():
    col = MagicMock()
    col.get.return_value = {
        "ids": ["d1", "d2"],
        "documents": ["long document one content here", "different document two here"],
        "metadatas": [{"wing": "a"}, {"wing": "a"}],
    }
    col.query.return_value = {
        "ids": [["d1"]],
        "distances": [[0.8]],  # far apart = unique
    }
    kept, deleted = dedup.dedup_source_group(col, ["d1", "d2"], threshold=0.15, dry_run=True)
    assert len(kept) == 2
    assert len(deleted) == 0


def test_dedup_source_group_with_duplicate():
    col = MagicMock()
    col.get.return_value = {
        "ids": ["d1", "d2"],
        "documents": [
            "long document content that is fairly long",
            "long document content that is fairly long",
        ],
        "metadatas": [{"wing": "a"}, {"wing": "a"}],
    }
    col.query.return_value = {
        "ids": [["d1"]],
        "distances": [[0.05]],  # very close = duplicate
    }
    kept, deleted = dedup.dedup_source_group(col, ["d1", "d2"], threshold=0.15, dry_run=True)
    assert len(kept) == 1
    assert len(deleted) == 1


def test_dedup_source_group_short_docs_deleted():
    col = MagicMock()
    col.get.return_value = {
        "ids": ["d1", "d2"],
        "documents": ["long enough document to keep in the palace", "tiny"],
        "metadatas": [{"wing": "a"}, {"wing": "a"}],
    }
    kept, deleted = dedup.dedup_source_group(col, ["d1", "d2"], threshold=0.15, dry_run=True)
    assert "d2" in deleted  # too short


def test_dedup_source_group_empty_doc_deleted():
    col = MagicMock()
    col.get.return_value = {
        "ids": ["d1", "d2"],
        "documents": ["real document content here that is long enough", None],
        "metadatas": [{"wing": "a"}, {"wing": "a"}],
    }
    kept, deleted = dedup.dedup_source_group(col, ["d1", "d2"], threshold=0.15, dry_run=True)
    assert "d2" in deleted


def test_dedup_source_group_live_deletes():
    col = MagicMock()
    col.get.return_value = {
        "ids": ["d1", "d2"],
        "documents": ["long document content here enough", "long document content here enough"],
        "metadatas": [{"wing": "a"}, {"wing": "a"}],
    }
    col.query.return_value = {
        "ids": [["d1"]],
        "distances": [[0.05]],
    }
    kept, deleted = dedup.dedup_source_group(col, ["d1", "d2"], threshold=0.15, dry_run=False)
    col.delete.assert_called_once()


def test_dedup_source_group_query_failure_keeps():
    col = MagicMock()
    col.get.return_value = {
        "ids": ["d1", "d2"],
        "documents": [
            "long document one content here enough",
            "long document two content here enough",
        ],
        "metadatas": [{"wing": "a"}, {"wing": "a"}],
    }
    col.query.side_effect = Exception("query failed")
    kept, deleted = dedup.dedup_source_group(col, ["d1", "d2"], threshold=0.15, dry_run=True)
    assert len(kept) == 2  # both kept on error


# ── show_stats ────────────────────────────────────────────────────────


def _install_mock_collection(mock_get_collection, collection):
    mock_get_collection.return_value = collection
    return collection


@patch("mempalace.dedup.get_collection")
def test_show_stats(mock_get_collection, tmp_path):
    mock_col = MagicMock()
    mock_col.count.return_value = 5
    mock_col.get.side_effect = [
        {
            "ids": ["d1", "d2", "d3", "d4", "d5"],
            "metadatas": [
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
                {"source_file": "a.txt"},
            ],
        },
        {"ids": []},
    ]
    _install_mock_collection(mock_get_collection, mock_col)

    dedup.show_stats(palace_path=str(tmp_path))  # should not raise


# ── dedup_palace ──────────────────────────────────────────────────────


@patch("mempalace.dedup.dedup_source_group")
@patch("mempalace.dedup.get_source_groups")
@patch("mempalace.dedup.get_collection")
def test_dedup_palace_dry_run(mock_get_collection, mock_groups, mock_dedup_group, tmp_path):
    mock_col = MagicMock()
    mock_col.count.return_value = 10
    _install_mock_collection(mock_get_collection, mock_col)

    mock_groups.return_value = {"a.txt": ["d1", "d2", "d3", "d4", "d5"]}
    mock_dedup_group.return_value = (["d1", "d2", "d3"], ["d4", "d5"])

    dedup.dedup_palace(palace_path=str(tmp_path), dry_run=True)
    mock_dedup_group.assert_called_once()


@patch("mempalace.dedup.get_source_groups")
@patch("mempalace.dedup.get_collection")
def test_dedup_palace_aborts_on_hnsw_divergence(mock_get_collection, mock_groups, tmp_path):
    """dedup_palace's OWN count() print (a few lines before it calls
    get_source_groups) is a separate call site from #92 -- count() on a
    diverged segment can hard-crash the process, so this print must never
    be reached either when hnsw_capacity_status reports divergence."""
    mock_col = MagicMock()
    mock_col.count.side_effect = AssertionError("count() must not be called when diverged")
    _install_mock_collection(mock_get_collection, mock_col)

    with patch(
        "mempalace.backends.chroma.hnsw_capacity_status",
        return_value={"diverged": True, "message": "test divergence"},
    ):
        dedup.dedup_palace(palace_path=str(tmp_path), dry_run=True)

    mock_groups.assert_not_called()


@patch("mempalace.dedup.dedup_source_group")
@patch("mempalace.dedup.get_source_groups")
@patch("mempalace.dedup.get_collection")
def test_dedup_palace_with_wing(mock_get_collection, mock_groups, mock_dedup_group, tmp_path):
    mock_col = MagicMock()
    mock_col.count.return_value = 10
    _install_mock_collection(mock_get_collection, mock_col)

    mock_groups.return_value = {}
    dedup.dedup_palace(palace_path=str(tmp_path), wing="test_wing", dry_run=True)
    mock_groups.assert_called_once_with(
        mock_col, 5, None, wing="test_wing", palace_path=str(tmp_path)
    )


@patch("mempalace.dedup.dedup_source_group")
@patch("mempalace.dedup.get_source_groups")
@patch("mempalace.dedup.get_collection")
def test_dedup_palace_no_groups(mock_get_collection, mock_groups, mock_dedup_group, tmp_path):
    mock_col = MagicMock()
    mock_col.count.return_value = 3
    _install_mock_collection(mock_get_collection, mock_col)

    mock_groups.return_value = {}
    dedup.dedup_palace(palace_path=str(tmp_path), dry_run=True)
    mock_dedup_group.assert_not_called()


class _CappedCollection:
    """A collection that refuses a get() of more ids than a backend's bind-parameter limit allows."""

    def __init__(self, n, cap):
        self.cap = cap
        self.gets = []
        self.docs = {f"d{i}": f"document number {i} with enough text to keep" for i in range(n)}

    def get(self, ids=None, include=None, **_):
        self.gets.append(len(ids))
        if len(ids) > self.cap:
            raise RuntimeError(f"number of parameters must be between 0 and {self.cap}")
        return {
            "ids": list(ids),
            "documents": [self.docs[i] for i in ids],
            "metadatas": [{"wing": "a"} for _ in ids],
        }

    def query(self, query_texts, n_results, include):
        return {"ids": [[]], "distances": [[]]}

    def delete(self, ids):
        raise AssertionError("a dry run must not delete")


def test_dedup_source_group_reads_a_large_source_in_batches():
    """A source with more drawers than one query's parameter limit (postgres: 65535) is read in pieces."""
    cap = getattr(dedup, "GET_BATCH_SIZE", 500)
    n = cap * 2 + 7
    col = _CappedCollection(n, cap=cap)
    kept, deleted = dedup.dedup_source_group(col, list(col.docs), threshold=0.15, dry_run=True)
    assert len(kept) == n and deleted == []
    assert max(col.gets) <= cap
    assert sum(col.gets) == n


def test_get_batch_size_fits_the_postgres_parameter_limit():
    assert 0 < dedup.GET_BATCH_SIZE < 65535


class _UnorderedCollection:
    """A backend whose get(ids=...) returns rows in its own order, not the order asked
    (postgres: an unpaged ``id IN (...)`` has no ORDER BY), and may miss an id."""

    def __init__(self, docs, reverse, missing=()):
        self.docs, self.reverse, self.missing = docs, reverse, set(missing)

    def get(self, ids=None, include=None, **_):
        rows = sorted((i for i in ids if i not in self.missing), reverse=self.reverse)
        return {
            "ids": rows,
            "documents": [self.docs[i] for i in rows],
            "metadatas": [{"wing": "a"} for _ in rows],
        }

    def query(self, query_texts, n_results, include):
        # Every equal text is a near-exact match of every other. All of them come back
        # (n_results ignored) so the test turns only on which drawer the sort puts first.
        hits = sorted(i for i, d in self.docs.items() if d == query_texts[0])
        return {"ids": [hits], "distances": [[0.01] * len(hits)]}

    def delete(self, ids):
        raise AssertionError("a dry run must not delete")


@pytest.mark.parametrize("batch", [1, 2, 5000])
@pytest.mark.parametrize("reverse", [False, True])
def test_dedup_source_group_keeps_the_same_drawer_whatever_order_the_backend_returns(
    monkeypatch, batch, reverse
):
    """Equal-length duplicates: the drawer kept is the smallest id, whatever order the
    backend returns rows in and however the ids are batched, so a dry run names the
    drawers a live run would delete."""
    monkeypatch.setattr(dedup, "GET_BATCH_SIZE", batch)
    text = "the same exchange mined twice, long enough to compare"
    docs = {
        "d3": text,
        "d1": text,
        "d2": text,
        "d0": "a different and much longer drawer that stays",
    }
    col = _UnorderedCollection(docs, reverse=reverse)
    kept, deleted = dedup.dedup_source_group(col, ["d3", "d1", "d2", "d0"], threshold=0.15)
    assert sorted(kept) == ["d0", "d1"]
    assert sorted(deleted) == ["d2", "d3"]


def test_dedup_source_group_skips_an_id_the_backend_does_not_return():
    """A drawer gone between grouping and reading is neither kept nor deleted."""
    text = "a drawer with enough text to be compared at all"
    docs = {"d1": text, "d2": "another drawer, different and with enough text"}
    col = _UnorderedCollection(docs, reverse=False, missing={"d2"})
    kept, deleted = dedup.dedup_source_group(col, ["d1", "d2"], threshold=0.15)
    assert kept == ["d1"] and deleted == []
