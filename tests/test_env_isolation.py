"""Env vars mempalace writes into its own process must not outlive the test that wrote them.

``cli`` (``--palace``, ``--backend``), ``service``, ``daemon`` and the MCP guards set
``MEMPALACE_PALACE_PATH``, ``MEMPALACE_BACKEND`` and ``MEMPALACE_BACKEND_EXPLICIT`` in
``os.environ``. A test that ran one of them in-process left the value for every later
test: in shard order, test_cli_json_every_verb's real ``init --palace <tmp>`` pointed
later config reads at a missing palace (hub forward, MCP palace queries, grouped
counts all failed; Flow 8c23e906, daa1bd49, 9b08064b). These two tests run in this
order: the first writes the vars as that code does, the second must not see them.
"""

import os

_WRITTEN = {
    "MEMPALACE_PALACE_PATH": "/nonexistent/env-isolation-palace",
    "MEMPALACE_BACKEND": "env-isolation-backend",
    "MEMPALACE_BACKEND_EXPLICIT": "env-isolation-backend",
}


def test_a_written_palace_env_is_set_inside_its_test():
    for name, value in _WRITTEN.items():
        os.environ[name] = value
    assert all(os.environ[name] == value for name, value in _WRITTEN.items())


def test_the_next_test_does_not_see_it():
    leaked = {
        name: os.environ.get(name) for name in _WRITTEN if os.environ.get(name) == _WRITTEN[name]
    }
    assert leaked == {}, f"left over from the previous test: {sorted(leaked)}"
