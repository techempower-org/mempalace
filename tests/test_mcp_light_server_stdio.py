"""mcp_light_server must not leave mcp_server holding stderr as "the real stdout".

mcp_light_server points sys.stdout at sys.stderr before it imports mcp_server.
On a first import, mcp_server then snapshots ``_REAL_STDOUT = sys.stdout``
(that is, stderr) and dups fd 1 (already a copy of fd 2). Any later
``mcp_server._restore_stdout()`` (the CLI's ``_import_mcp_server`` repair path
calls it) then "restores" stdout to stderr. In a pytest session that collects
test_mcp_light_server.py, this made
test_cli_diary.py::TestDiaryRead::test_import_helper_restores_a_hijacked_stdout
fail in suite order and pass alone.

The check runs in a fresh interpreter so the import order is the one under
test, whatever this session has already imported.
"""

import subprocess
import sys
import textwrap
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]

_PROBE = textwrap.dedent(
    """
    import sys
    from mempalace import mcp_light_server  # imports mcp_server under its redirect
    from mempalace import mcp_server

    bad = []
    if mcp_server._REAL_STDOUT is sys.stderr:
        bad.append("snapshot")
    mcp_server._restore_stdout()
    if sys.stdout is sys.stderr:
        bad.append("restore")
    sys.stderr.write("BAD=" + ",".join(bad) + "\\n")
    sys.exit(1 if bad else 0)
    """
)


def test_mcp_server_imported_by_the_light_server_keeps_a_real_stdout():
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=_REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
