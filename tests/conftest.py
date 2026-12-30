"""
conftest.py — Shared fixtures for MemPalace tests.

Provides isolated palace and knowledge graph instances so tests never
touch the user's real data or leak temp files on failure.

HOME is redirected to a temp directory at module load time — before any
mempalace imports — so that module-level initialisations (e.g.
``_kg = KnowledgeGraph()`` in mcp_server) write to a throwaway location
instead of the real user profile.
"""

import atexit
import os
import hashlib
import math
import re
import shutil
import sys
import tempfile

# ── A temp root whose ancestors are private (tests/_private_tmp.py) ────
# Asked here, before HOME is isolated below: its first candidate is the real
# user cache. Only when TMPDIR's own chain would fail the checkpoint store's
# rule do the session's HOME and pytest's basetemp move.
from _private_tmp import header_line, private_tmp_root  # noqa: E402
import _no_network  # noqa: E402  (no phone-home: installed in pytest_configure)

_PRIVATE_TMP_ROOT, _PRIVATE_TMP_STATE = private_tmp_root()
_private_basetemp = None

# ── Isolate HOME before any mempalace imports ──────────────────────────
_original_env = {}
_session_tmp = tempfile.mkdtemp(prefix="mempalace_session_", dir=_PRIVATE_TMP_ROOT)
# Removed when the process exits, whatever ran: the session fixture's teardown
# below only runs when a test was set up, so a run with no test (--collect-only,
# a -k that selects nothing, a collection error, a nested pytest) left it behind.
atexit.register(shutil.rmtree, _session_tmp, True)

for _var in ("HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"):
    _original_env[_var] = os.environ.get(_var)

os.environ["HOME"] = _session_tmp
os.environ["USERPROFILE"] = _session_tmp
os.environ["HOMEDRIVE"] = os.path.splitdrive(_session_tmp)[0] or "C:"
os.environ["HOMEPATH"] = os.path.splitdrive(_session_tmp)[1] or _session_tmp

# ── Unset daemon-routing env vars for the test session ────────────────
# Tests build local-palace fixtures and exercise mcp_server's local
# handlers directly. With ``PALACE_DAEMON_URL`` set in the developer's
# shell env (e.g. http://familiar:8085 in JP's case), the new
# routing gate in :func:`mempalace.mcp_server.handle_request` would
# forward those test calls to the live daemon and fail. Tests that
# specifically exercise the daemon path (test_mcp_server_daemon.py)
# set the env explicitly via ``patch.dict``.
for _daemon_var in ("PALACE_DAEMON_URL", "PALACE_DAEMON_STRICT", "PALACE_API_KEY"):
    _original_env[_daemon_var] = os.environ.get(_daemon_var)
    os.environ.pop(_daemon_var, None)

# Now it is safe to import mempalace modules that trigger initialisation.
import chromadb  # noqa: E402
import pytest  # noqa: E402

from mempalace.config import MempalaceConfig  # noqa: E402
from mempalace.knowledge_graph import KnowledgeGraph  # noqa: E402

_TEST_EMBED_DIM = 384
_TEST_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_REAL_EMBEDDING_TEST_MODULES = {
    "test_embedding",
    "test_embedding_api",
    "test_embeddinggemma",
    # Fork: adaptmem_ft dispatch tests assert on the real encoder classes;
    # the stub EF would swallow the model= dispatch they exist to verify.
    "test_adaptmem_ft",
    "test_embeddinggemma2",
    "test_embeddinggemma2_device",
    "test_embeddinggemma2_integration",
    "test_embedding_model_fallback",
}


def _stable_test_embedding(text: str) -> list[float]:
    """Small deterministic embedding for tests that do not test ONNX itself."""
    vec = [0.0] * _TEST_EMBED_DIM
    tokens = _TEST_TOKEN_RE.findall((text or "").lower())
    if not tokens:
        tokens = [""]
    for token in tokens:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        vec[int.from_bytes(digest[:4], "little") % _TEST_EMBED_DIM] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class _StableTestEmbeddingFunction:
    @staticmethod
    def name() -> str:
        return "default"

    @staticmethod
    def build_from_config(config):
        _StableTestEmbeddingFunction.validate_config(config)
        return _StableTestEmbeddingFunction()

    @staticmethod
    def validate_config(config) -> None:
        return

    def get_config(self) -> dict:
        return {}

    def is_legacy(self) -> bool:
        return False

    def default_space(self) -> str:
        return "cosine"

    def supported_spaces(self) -> list[str]:
        return ["cosine", "l2", "ip"]

    def embed_query(self, input):
        return self(input=input)

    def __call__(self, input):
        return [_stable_test_embedding(str(text)) for text in list(input or [])]


# Redirect ChromaDB's ONNX model cache back to the real user's cache so tests
# don't re-download the 79 MB model on every run. The HOME redirect above
# would otherwise point ONNXMiniLM_L6_V2.DOWNLOAD_PATH at the empty temp dir.
try:
    from pathlib import Path  # noqa: E402
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import (  # noqa: E402
        ONNXMiniLM_L6_V2,
    )

    _real_home = _original_env.get("USERPROFILE") or _original_env.get("HOME")
    if _real_home:
        _real_cache = Path(_real_home) / ".cache" / "chroma" / "onnx_models" / "all-MiniLM-L6-v2"
        if _real_cache.exists():
            ONNXMiniLM_L6_V2.DOWNLOAD_PATH = _real_cache
except ImportError:
    pass


@pytest.fixture(autouse=True)
def _stable_embedding_function_for_tests(request, monkeypatch):
    """Keep ordinary tests off ChromaDB's native ONNX embedding path.

    Module-sized Windows runs were crashing inside onnxruntime after many raw
    Chroma add/query calls. The embedding-specific tests opt out below; every
    other test gets a deterministic in-process EF so it still exercises vector
    writes/search without loading native ONNX sessions.
    """
    module_name = getattr(getattr(request, "module", None), "__name__", "")
    if module_name in _REAL_EMBEDDING_TEST_MODULES:
        yield
        return

    ef = _StableTestEmbeddingFunction()

    import mempalace.backends.chroma as chroma_mod
    import mempalace.backends.embedding_wrapper as embedding_wrapper
    import mempalace.embedding as embedding_mod
    from chromadb.api.types import DefaultEmbeddingFunction

    monkeypatch.setattr(DefaultEmbeddingFunction, "__call__", lambda self, input: ef(input=input))
    monkeypatch.setattr(
        DefaultEmbeddingFunction, "embed_query", lambda self, input: ef(input=input)
    )
    monkeypatch.setattr(embedding_mod, "get_embedding_function", lambda *_, **__: ef)
    monkeypatch.setattr(
        chroma_mod.ChromaBackend, "_resolve_embedding_function", staticmethod(lambda **_: ef)
    )
    monkeypatch.setattr(embedding_wrapper, "_embed_texts", lambda texts, **_: ef(input=list(texts)))
    yield


def pytest_collection_modifyitems(config, items):
    """The modules that load the real ONNX embedder may download its model on a cold cache: they are ``network``."""
    for item in items:
        module_name = getattr(getattr(item, "module", None), "__name__", "")
        if module_name in _REAL_EMBEDDING_TEST_MODULES:
            item.add_marker(pytest.mark.network)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_setup(item):
    """The ``network`` exemption covers the test's whole setup, module and session fixtures included."""
    _no_network.set_allow(item.get_closest_marker("network") is not None)
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """...and its whole teardown: higher-scoped cleanup that runs after this test keeps its marker; then it ends."""
    _no_network.set_allow(item.get_closest_marker("network") is not None)
    yield
    _no_network.set_allow(False)


@pytest.fixture(autouse=True)
def _no_phone_home(request):
    """CLAUDE.md "Privacy by architecture": a non-loopback connect fails the test (tests/_no_network.py) unless the
    test is marked ``network``. The failure comes at teardown, so a client that swallows the refusal still fails."""
    _no_network.begin(allow=request.node.get_closest_marker("network") is not None)
    yield
    blocked = _no_network.end()
    if blocked:
        where = ", ".join(sorted({a for a, _in_test in blocked}))
        between = any(not in_test for _a, in_test in blocked)
        pytest.fail(
            f"{len(blocked)} non-loopback connect(s) refused: {where}"
            + (
                " (some made between tests, likely an earlier test's background thread)"
                if between
                else ""
            )
            + "; mark the test @pytest.mark.network if it must reach the network",
            pytrace=False,
        )


def _reset_loaded_mcp_writer_state(mcp_server) -> None:
    """Release process-global MCP writer state between tests.

    The atexit-registration flag is deliberately preserved. Its callback is
    registered for the lifetime of the Python process, so resetting the flag
    would allow later writer acquisitions to register duplicate callbacks.
    """
    release_writer_lock = getattr(
        mcp_server,
        "_release_mcp_writer_lock",
        None,
    )
    try:
        if callable(release_writer_lock):
            release_writer_lock()
    finally:
        # Normalize status even when the prior test left a failed/read-only
        # attempt rather than an acquired context manager.
        for name, value in (
            ("_MCP_WRITER_LOCK_CM", None),
            ("_MCP_WRITER_READ_ONLY", False),
            ("_MCP_WRITER_LOCK_FAILED", False),
            ("_MCP_WRITER_LOCK_ERROR", ""),
        ):
            if hasattr(mcp_server, name):
                setattr(mcp_server, name, value)


@pytest.fixture(autouse=True)
def _release_palace_anchors():
    """Close anchor connections on ``chroma.sqlite3`` after each test.

    On Linux mempalace keeps one idle connection per database inode for the life
    of the process; across thousands of temporary palaces that would run the
    test process out of descriptors. Only acts when the module is loaded.
    """
    yield
    import sys

    inproc = sys.modules.get("mempalace.backends._inproc_sqlite")
    if inproc is not None:
        inproc.release_all()


@pytest.fixture(autouse=True)
def _reset_mcp_cache(monkeypatch):  # noqa: C901 — merged fork+upstream cached-module resets; see #383 sync
    """Reset cached MCP state between tests without importing mcp_server.

    If mempalace.mcp_server is already imported, release its writer lease,
    reset writer-status globals, and close/clear its KG and storage caches. If
    it has not been imported, leave it unloaded so fork/spawn-based tests do
    not inherit extra Chroma/SQLite state.

    ``monkeypatch`` is an intentional ordering dependency. This fixture must
    tear down before monkeypatch restores module globals; otherwise a writer
    context acquired after a test patches ``_MCP_WRITER_LOCK_CM`` can be
    discarded without its ``__exit__`` method running.
    """
    del monkeypatch

    def _clear_cache():  # noqa: C901 — merged fork+upstream cached-module resets
        try:
            import sys

            mcp_server = sys.modules.get("mempalace.mcp_server")
            if mcp_server is not None:
                stop_sync = getattr(mcp_server, "_stop_peer_sync_thread", None)
                if callable(stop_sync):
                    try:
                        stop_sync()
                    except Exception:
                        pass

                _reset_loaded_mcp_writer_state(mcp_server)
                for kg in list(getattr(mcp_server, "_kg_by_path", {}).values()):
                    close = getattr(kg, "close", None)
                    if close is not None:
                        try:
                            close()
                        except Exception:
                            pass

                if hasattr(mcp_server, "_kg_by_path"):
                    mcp_server._kg_by_path.clear()

                for ls in list(getattr(mcp_server, "_logstream_by_path", {}).values()):
                    close = getattr(ls, "close", None)
                    if close is not None:
                        try:
                            close()
                        except Exception:
                            pass

                if hasattr(mcp_server, "_logstream_by_path"):
                    mcp_server._logstream_by_path.clear()

                # Close (not just dereference) the cached chromadb client so its
                # rust-side file handles are released; on Windows a bare deref
                # leaves them locked and leaks across the session (#1128).
                cached_client = getattr(mcp_server, "_client_cache", None)
                if cached_client is not None:
                    close = getattr(cached_client, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            pass
                mcp_server._client_cache = None
                mcp_server._collection_cache = None
                if hasattr(mcp_server, "_collection_cache_backend"):
                    mcp_server._collection_cache_backend = None
                if hasattr(mcp_server, "_collection_cache_palace"):
                    mcp_server._collection_cache_palace = None
                if hasattr(mcp_server, "_collection_open_error"):
                    mcp_server._collection_open_error = None
                if hasattr(mcp_server, "_palace_db_inode"):
                    mcp_server._palace_db_inode = 0
                if hasattr(mcp_server, "_palace_db_mtime"):
                    mcp_server._palace_db_mtime = 0.0
                # The metadata cache is keyed by nothing but TTL, so a prior
                # test's palace contents survive into the next function-scoped
                # palace and pollute tag/taxonomy reads. Clear it too.
                if hasattr(mcp_server, "_metadata_cache"):
                    mcp_server._metadata_cache = None
                if hasattr(mcp_server, "_metadata_cache_time"):
                    mcp_server._metadata_cache_time = 0
                # Postgres backend handle + IDF corpus snapshot are likewise
                # not palace-keyed: a prior test's backend/corpus could leak
                # foreign drawers into the next test's tag/auto-extract reads.
                if hasattr(mcp_server, "_postgres_backend_cache"):
                    mcp_server._postgres_backend_cache = None
                if hasattr(mcp_server, "_idf_cache"):
                    mcp_server._idf_cache = None
        except AttributeError:
            pass

        try:
            # Reset the per-process quarantine gate so tests don't leak
            # state through ChromaBackend._quarantined_paths, and drop cached
            # HNSW capacity verdicts (#1471) for the same reason — a test that
            # reuses a palace path would otherwise inherit the previous test's
            # verdict.
            from mempalace.backends.chroma import ChromaBackend, reset_hnsw_capacity_cache

            ChromaBackend._quarantined_paths.clear()
            reset_hnsw_capacity_cache()
        except (ImportError, AttributeError):
            pass

        # Release chromadb clients opened through the backend layer. Many tests
        # reach the store via palace.get_collection() (sweep, repair, CLI, ...),
        # which caches one PersistentClient per palace_path on the long-lived
        # backend singleton and never closes it. chromadb frees the rust-side
        # SQLite/HNSW file handles only on client.close(); on POSIX the open
        # handles are harmless, but on Windows they stay locked and accumulate
        # across the session until a later test's HNSW segment write fails
        # (#1128 Windows CI). close_palace() closes the client and drops the
        # handle without marking the backend closed, so it stays reusable.
        try:
            from mempalace import palace as _palace

            backend = getattr(_palace, "_DEFAULT_BACKEND", None)
            clients = getattr(backend, "_clients", None)
            if clients:
                for path in list(clients):
                    try:
                        backend.close_palace(path)
                    except Exception:
                        pass
        except (ImportError, AttributeError):
            pass

        try:
            # ChromaDB keeps a process-global registry of PersistentClient
            # "systems" keyed by settings. mkdtemp can hand out a path that
            # collides with a just-deleted one, so a later function-scoped
            # palace can resolve to a prior test's cached system and read its
            # drawers (observed as foreign tags leaking into tag/taxonomy
            # tests under full-suite ordering). Dropping the cache forces a
            # fresh system per test. No-op if the chromadb internal moves.
            # The Systems are STOPPED first: a clear alone leaves a raw
            # PersistentClient's handles open until a full gc pass, and they
            # piled up past a 1024 fd limit (_chroma_reset.py).
            from _chroma_reset import stop_and_clear_chroma_systems

            stop_and_clear_chroma_systems()
        except (ImportError, AttributeError):
            pass

        _close_backend_palace_clients()

    _clear_cache()
    yield
    _clear_cache()


def _close_backend_palace_clients():
    """Release chromadb clients opened through the backend layer.

    Many tests reach the store via palace.get_collection() (sweep, repair,
    CLI, ...), which caches one PersistentClient per palace_path on the
    long-lived backend singleton and never closes it. chromadb frees the
    rust-side SQLite/HNSW file handles only on client.close(); on POSIX the
    open handles are harmless, but on Windows they stay locked and accumulate
    across the session until a later test's HNSW segment write fails
    (#1128 Windows CI). close_palace() closes the client and drops the
    handle without marking the backend closed, so it stays reusable.
    """
    try:
        from mempalace import palace as _palace

        backend = getattr(_palace, "_DEFAULT_BACKEND", None)
        clients = getattr(backend, "_clients", None)
        if clients:
            for path in list(clients):
                try:
                    backend.close_palace(path)
                except Exception:
                    pass
    except (ImportError, AttributeError):
        pass


@pytest.fixture
def mempalace_entry_script():
    """Path of the ``mempalace`` entry script for a test that spawns it as a child, once it is shown to run THIS
    checkout (tests/_entry_script.py); a script from another checkout's editable install fails the test, loud."""
    from _entry_script import require_entry_script

    return require_entry_script()


@pytest.fixture(scope="session", autouse=True)
def _isolate_home():
    """Ensure HOME points to a temp dir for the entire test session.

    The env vars were already set at module level (above) so that
    module-level initialisations are captured.  This fixture simply
    restores the originals on teardown and cleans up the temp dir.
    """
    yield
    for var, orig in _original_env.items():
        if orig is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = orig
    shutil.rmtree(_session_tmp, ignore_errors=True)


@pytest.fixture
def tmp_dir():
    """Create and auto-cleanup a temporary directory."""
    d = tempfile.mkdtemp(prefix="mempalace_test_")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def palace_path(tmp_dir):
    """Path to an empty palace directory inside tmp_dir."""
    p = os.path.join(tmp_dir, "palace")
    os.makedirs(p)
    return p


@pytest.fixture
def config(tmp_dir, palace_path):
    """A MempalaceConfig pointing at the temp palace."""
    cfg_dir = os.path.join(tmp_dir, "config")
    os.makedirs(cfg_dir)
    import json

    with open(os.path.join(cfg_dir, "config.json"), "w") as f:
        json.dump({"palace_path": palace_path}, f)
    return MempalaceConfig(config_dir=cfg_dir)


@pytest.fixture
def collection(palace_path):
    """A ChromaDB collection pre-seeded in the temp palace."""
    client = chromadb.PersistentClient(path=palace_path)
    col = client.get_or_create_collection("mempalace_drawers", metadata={"hnsw:space": "cosine"})
    yield col
    client.delete_collection("mempalace_drawers")
    # close() (not a bare dereference) releases chromadb's rust-side SQLite/HNSW
    # file handles. On Windows a mere `del` leaves them locked, so the temp
    # palace cannot be removed and handles leak across the whole test session
    # until a later test's HNSW write fails (#1128 Windows CI).
    client.close()


@pytest.fixture
def seeded_collection(collection):
    """Collection with a handful of representative drawers."""
    collection.add(
        ids=[
            "drawer_proj_backend_aaa",
            "drawer_proj_backend_bbb",
            "drawer_proj_frontend_ccc",
            "drawer_notes_planning_ddd",
        ],
        documents=[
            "The authentication module uses JWT tokens for session management. "
            "Tokens expire after 24 hours. Refresh tokens are stored in HttpOnly cookies.",
            "Database migrations are handled by Alembic. We use PostgreSQL 15 "
            "with connection pooling via pgbouncer.",
            "The React frontend uses TanStack Query for server state management. "
            "All API calls go through a centralized fetch wrapper.",
            "Sprint planning: migrate auth to passkeys by Q3. "
            "Evaluate ChromaDB alternatives for vector search.",
        ],
        metadatas=[
            {
                "wing": "project",
                "room": "backend",
                "source_file": "auth.py",
                "chunk_index": 0,
                "added_by": "miner",
                "filed_at": "2026-01-01T00:00:00",
            },
            {
                "wing": "project",
                "room": "backend",
                "source_file": "db.py",
                "chunk_index": 0,
                "added_by": "miner",
                "filed_at": "2026-01-02T00:00:00",
            },
            {
                "wing": "project",
                "room": "frontend",
                "source_file": "App.tsx",
                "chunk_index": 0,
                "added_by": "miner",
                "filed_at": "2026-01-03T00:00:00",
            },
            {
                "wing": "notes",
                "room": "planning",
                "source_file": "sprint.md",
                "chunk_index": 0,
                "added_by": "miner",
                "filed_at": "2026-01-04T00:00:00",
            },
        ],
    )
    return collection


@pytest.fixture
def kg(tmp_dir):
    """An isolated KnowledgeGraph using a temp SQLite file."""
    db_path = os.path.join(tmp_dir, "test_kg.sqlite3")
    graph = KnowledgeGraph(db_path=db_path)
    yield graph
    graph.close()


@pytest.fixture
def seeded_kg(kg):
    """KnowledgeGraph pre-loaded with sample triples."""
    kg.add_entity("Alice", entity_type="person")
    kg.add_entity("Max", entity_type="person")
    kg.add_entity("swimming", entity_type="activity")
    kg.add_entity("chess", entity_type="activity")

    kg.add_triple("Alice", "parent_of", "Max", valid_from="2015-04-01")
    kg.add_triple("Max", "does", "swimming", valid_from="2025-01-01")
    kg.add_triple("Max", "does", "chess", valid_from="2024-06-01")
    kg.add_triple("Alice", "works_at", "Acme Corp", valid_from="2020-01-01", valid_to="2024-12-31")
    kg.add_triple("Alice", "works_at", "NewCo", valid_from="2025-01-01")

    return kg


@pytest.fixture(autouse=True)
def _reset_palace_graph_postgres_state():
    """Clear palace_graph's last-good graph and failure time between tests.

    invalidate_graph_cache() keeps both on purpose (a write is not a sign
    postgres recovered), so tests that drive a failed aggregate would
    otherwise leak a stale graph or a retry window into the next test.
    """
    import sys

    yield
    pg = sys.modules.get("mempalace.palace_graph")
    if pg is not None:
        pg._graph_last_good = None
        pg._graph_last_good_at = 0.0
        pg._graph_pg_failed_at = 0.0


@pytest.fixture(autouse=True)
def _reset_postgres_status_cache():
    """mcp_server keeps the last postgres status result across calls."""
    import sys

    mcp = sys.modules.get("mempalace.mcp_server")
    if mcp is not None and hasattr(mcp, "_pg_status_cache"):
        mcp._pg_status_cache = None
    yield
    mcp = sys.modules.get("mempalace.mcp_server")
    if mcp is not None and hasattr(mcp, "_pg_status_cache"):
        mcp._pg_status_cache = None


@pytest.fixture(autouse=True)
def _clear_configured_collection_name_cache():
    """``get_configured_collection_name()`` is lru_cached for the process, so a test that changes
    MEMPALACE_COLLECTION_NAME (or the config file) would otherwise leak its name into every later test."""
    from mempalace.config import get_configured_collection_name

    get_configured_collection_name.cache_clear()
    yield
    get_configured_collection_name.cache_clear()


def _cpu_best(fn, repeats: int) -> float:
    """Best-of-`repeats` CPU time of fn() (this process only), with any line tracer suspended."""
    import sys
    import time

    tracer = sys.gettrace()
    sys.settrace(None)
    try:
        best = float("inf")
        for _ in range(repeats):
            t0 = time.process_time()
            fn()
            best = min(best, time.process_time() - t0)
        return best
    finally:
        sys.settrace(tracer)


def assert_scales_linearly(
    make, run, n: int, factor: int = 8, slack: float = 2.0, repeats: int = 3
) -> None:
    """Fail when run(make(factor * n)) costs more than `slack` x linear growth over run(make(n)).

    Load-proof by construction (Flow fbc43bb9): a ratio of two CPU-time measurements of this process, each the best of
    `repeats`, not a wall-clock bound. Other processes on the host barely move CPU time, and the ratio cancels the
    host's speed and coverage's tracer. Quadratic work grows factor**2 (64x at 8x the input) against a bound of
    factor * slack (16x); the small floor keeps a run too short to time from deciding alone.
    """
    small = _cpu_best(lambda: run(make(n)), repeats)
    large = _cpu_best(lambda: run(make(factor * n)), repeats)
    assert large < factor * slack * small + 0.02, (
        f"{factor}x the input cost {large / max(small, 1e-9):.1f}x the CPU time "
        f"(small {small:.4f}s, large {large:.4f}s): superlinear"
    )


@pytest.fixture
def scales_linearly():
    """The linear-time check as a fixture: scales_linearly(make, run, n=...)."""
    return assert_scales_linearly


# Env vars mempalace itself writes into os.environ when run in-process: cli --palace/--backend (cmd_init,
# cmd_query, _apply_backend_arg), service, daemon, the MCP guards and the hermes bridge.
_MEMPALACE_WRITTEN_ENV = (
    "MEMPALACE_PALACE_PATH",
    "MEMPALACE_BACKEND",
    "MEMPALACE_BACKEND_EXPLICIT",
)


@pytest.fixture(autouse=True)
def _restore_mempalace_written_env():
    """Each test ends with the env vars mempalace writes as they were when it started (Flow 8c23e906).

    A test that ran one of those paths in-process left its value for every later test: in shard order,
    test_cli_json_every_verb's real ``init --palace <tmp>`` left MEMPALACE_PALACE_PATH set, and six later tests
    read config from that missing palace (test_hub_forward, test_mcp_light_server, test_palace_graph).
    tests/test_env_isolation.py pins this.
    """
    saved = {name: os.environ.get(name) for name in _MEMPALACE_WRITTEN_ENV}
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.fixture(autouse=True)
def _reset_backend_instances():
    """Each test ends with the backend registry reset (row e6432ca0).

    get_backend() keeps one instance per backend name for the whole process, and an instance keeps state between
    calls (SQLiteExactBackend: open handles per palace path). A test that leaves one behind can turn the next test's
    open into CollectionNotInitializedError: with the locked dependencies, fail_closed[mempalace_drawers] failed after
    fail_closed[mempalace_assets], and lock_only_during_inference[sqlite_exact-code] after [sqlite_exact-search];
    reset_backends() between them made both pairs pass. The registry asks tests that need isolation to call it.
    """
    yield
    from mempalace.backends import reset_backends

    reset_backends()


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    """pytest's basetemp under the private root when TMPDIR's chain is not private (tests/_private_tmp.py). A fresh
    0700 directory per run, so two runs never share one; never on an xdist worker (the controller's basetemp holds
    the workers'), never over an explicit --basetemp."""
    global _private_basetemp
    _no_network.install()
    if _PRIVATE_TMP_ROOT and config.option.basetemp is None and not hasattr(config, "workerinput"):
        _private_basetemp = tempfile.mkdtemp(prefix="mempalace_pytest_", dir=_PRIVATE_TMP_ROOT)
        config.option.basetemp = _private_basetemp


def pytest_report_header(config):
    """One line when the temp root moved, or when it could not: the reason, not the paths."""
    return header_line(_PRIVATE_TMP_STATE)


def pytest_sessionfinish(session, exitstatus):
    """The private basetemp goes after a passing run; after a failing one it stays, like the failed tests' dirs.

    It also drains the no-phone-home record once more: module- and session-scoped cleanup runs after the last test's
    ``_no_phone_home`` check, so a refusal made there (and swallowed) would otherwise leave a green run."""
    late = _no_network.end()
    if late:
        where = ", ".join(sorted({a for a, _in_test in late}))
        line = (
            f"no phone-home: after the last test: {len(late)} non-loopback connect(s) refused: {where} "
            "(made in fixture cleanup after the last test's check)"
        )
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(line, red=True)
        else:
            print(line, file=sys.stderr)
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        exitstatus = session.exitstatus
    if _private_basetemp and exitstatus == 0 and not hasattr(session.config, "workerinput"):
        shutil.rmtree(_private_basetemp, ignore_errors=True)
