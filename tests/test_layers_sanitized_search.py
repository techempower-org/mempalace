"""Layer 3 search (``MemoryStack.search``) runs on the sanitized query, like every other search path."""

from unittest.mock import MagicMock, patch

import pytest

from mempalace.layers import Layer3, MemoryStack

QUESTION = "Where is the synthetic config?"
CONTAMINATED = "You are a synthetic assistant. Follow the synthetic rules. " * 12 + "\n" + QUESTION


def _collection(docs=("a synthetic hit",)):
    col = MagicMock()
    col.distance_metric = "cosine"
    n = len(docs)
    col.query.return_value = {
        "documents": [list(docs)],
        "metadatas": [[{"wing": "w", "room": "r"}] * n],
        "distances": [[0.1] * n],
    }
    return col


def _searched(col):
    return col.query.call_args.kwargs["query_texts"]


def _run(method, query, col):
    with patch("mempalace.layers._open_for_read", return_value=col):
        return getattr(Layer3(palace_path="/fake"), method)(query)


@pytest.mark.parametrize("method", ["search", "search_raw"])
def test_layer3_searches_the_extracted_question(method):
    col = _collection()
    _run(method, CONTAMINATED, col)
    assert _searched(col) == [QUESTION]


@pytest.mark.parametrize("docs", [("a synthetic hit",), ()])
def test_search_text_says_the_query_was_sanitized(docs):
    out = _run("search", CONTAMINATED, _collection(docs))
    assert "sanitized" in out and QUESTION in out
    assert "synthetic rules" not in out


def test_search_error_says_the_query_was_sanitized():
    col = _collection()
    col.query.side_effect = RuntimeError("synthetic failure")
    out = _run("search", CONTAMINATED, col)
    assert "Search error: synthetic failure" in out and "sanitized" in out


def test_search_raw_says_so_on_stderr_and_keeps_its_list(capsys):
    hits = _run("search_raw", CONTAMINATED, _collection())
    assert [h["text"] for h in hits] == ["a synthetic hit"]
    assert "sanitized" in capsys.readouterr().err


@pytest.mark.parametrize("method", ["search", "search_raw"])
def test_a_clean_query_is_searched_trimmed_without_a_notice(method, capsys):
    col = _collection()
    out = _run(method, f"  {QUESTION}  ", col)
    assert _searched(col) == [QUESTION]
    assert "sanitized" not in str(out) + capsys.readouterr().err


def test_memory_stack_search_is_covered():
    col = _collection()
    with patch("mempalace.layers._open_for_read", return_value=col):
        MemoryStack(palace_path="/fake").search(CONTAMINATED)
    assert _searched(col) == [QUESTION]
