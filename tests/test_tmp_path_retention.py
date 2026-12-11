"""Passing tests leave no tmp_path behind (Flow 1b5b929c, 2026-12-10).

With pytest's default policy every test's tmp_path from the last 3 runs stays under $TMPDIR; on a host with a
small tmpfs /tmp the suite piled up hundreds of MB there. pyproject.toml sets the policy to "failed".
"""

from __future__ import annotations


def test_only_failed_tests_keep_their_tmp_path(request):
    assert request.config.getini("tmp_path_retention_policy") == "failed"
