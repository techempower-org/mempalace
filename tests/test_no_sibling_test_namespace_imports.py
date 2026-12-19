"""No test module imports a sibling through the ``tests`` namespace (#546).

``tests/`` has no ``__init__.py``, so ``tests`` is a namespace package over every ``sys.path``
entry with a ``tests/`` directory. The editable install puts the main checkout on ``sys.path``,
so ``from tests.test_x import Y`` run from a worktree (or an archive copy) loads the MAIN
checkout's ``test_x``: green on main and in CI, red in every other tree, and measuring the wrong
code either way. A sibling is loaded by file path instead
(``importlib.util.spec_from_file_location`` on ``pathlib.Path(__file__).with_name(...)``), as
``test_search_daemon_error_object.py`` does since #545.

``tests/benchmarks/`` is a regular package run only on request (``-m benchmark``); its imports
are its own and are left as they are.
"""

import ast
import pathlib
import re

TESTS = pathlib.Path(__file__).resolve().parent
EXEMPT = {TESTS / "benchmarks"}
DYNAMIC = re.compile(r"""import_module\(\s*["']tests(?:\.|["'])""")


def _modules():
    for path in sorted(TESTS.rglob("*.py")):
        if not any(parent in EXEMPT for parent in path.parents):
            yield path


def _namespace_imports(path: pathlib.Path) -> list:
    source = path.read_text(encoding="utf-8")
    found = []
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        for name in names:
            if name == "tests" or name.startswith("tests."):
                found.append(f"{path.relative_to(TESTS)}:{node.lineno} {name}")
    for i, line in enumerate(source.splitlines(), 1):
        if DYNAMIC.search(line):
            found.append(f"{path.relative_to(TESTS)}:{i} import_module(tests…)")
    return found


def test_no_test_module_imports_through_the_tests_namespace():
    offenders = [hit for path in _modules() for hit in _namespace_imports(path)]
    assert offenders == [], (
        "load a sibling test module by file path, not through the `tests` namespace "
        f"(it resolves to the editable install's checkout in a worktree): {offenders}"
    )


def test_the_guard_sees_each_import_form(tmp_path):
    """Positive control: every form the guard claims to catch is caught, and a plain helper is not."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import tests.test_a\n"
        "import tests\n"
        "from tests.test_b import X\n"
        "from tests import test_c\n"
        "import importlib\n"
        "m = importlib.import_module(" + "'tests.test_d')\n"
        "from _mcp_server_helpers import _patch\n"
        "from . import sibling\n"
        "import testsuite\n",
        encoding="utf-8",
    )
    global TESTS
    saved, TESTS = TESTS, tmp_path
    try:
        hits = _namespace_imports(probe)
    finally:
        TESTS = saved
    assert [h.split(" ", 1)[1] for h in hits] == [
        "tests.test_a",
        "tests",
        "tests.test_b",
        "tests",
        "import_module(tests…)",
    ]
