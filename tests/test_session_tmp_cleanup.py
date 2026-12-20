"""The session HOME that tests/conftest.py makes at import is removed when the pytest process ends, even when no
test ran.

conftest.py creates ``mempalace_session_<random>`` with ``tempfile.mkdtemp`` when it is imported, and only the
session fixture ``_isolate_home`` removed it, in its teardown. A run that sets up no test (``--collect-only``, a
``-k`` that selects nothing, a collection error, or a nested pytest started by a test) never set the fixture up, so
the directory stayed, empty, in TMPDIR: 213 on one host in one night. Each case below runs pytest in a subprocess
with TMPDIR pointing at a fresh private directory, records where conftest put the session HOME (a small plugin
writes the path at ``pytest_unconfigure``, so the check is not blind), and asserts it is gone once the process
exits.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_RECORDER = """
import os
import sys


def pytest_unconfigure(config):
    for mod in list(sys.modules.values()):
        path = getattr(mod, "_session_tmp", None)
        if isinstance(path, str) and os.path.basename(path).startswith("mempalace_session_"):
            with open(os.environ["SESSION_TMP_RECORD"], "w") as fh:
                fh.write(path)
            return
"""


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--collect-only", "-q"], id="collect-only"),
        pytest.param(["-q", "-k", "no_test_is_named_like_this"], id="nothing-selected"),
    ],
)
def test_a_run_that_sets_up_no_test_leaves_no_session_home(tmp_path, args):
    tmp = tmp_path / "tmpdir"
    tmp.mkdir(mode=0o700)
    plugdir = tmp_path / "plug"
    plugdir.mkdir()
    (plugdir / "session_tmp_recorder.py").write_text(_RECORDER)
    record = tmp_path / "session_tmp.txt"
    env = {
        **os.environ,
        "TMPDIR": str(tmp),
        "SESSION_TMP_RECORD": str(record),
        "PYTHONPATH": os.pathsep.join(
            filter(None, [str(plugdir), os.environ.get("PYTHONPATH", "")])
        ),
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            "session_tmp_recorder",
            *args,
            "tests/test_private_tmp.py",
        ],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode in (0, 5), result.stdout[-2000:] + result.stderr[-2000:]
    assert record.exists(), (
        "the recorder never saw conftest's session HOME (the check would be blind)"
    )
    session_home = record.read_text()
    assert os.path.basename(session_home).startswith("mempalace_session_")
    assert not os.path.exists(session_home), f"left behind: {session_home}"
    assert [n for n in os.listdir(tmp) if n.startswith("mempalace_session_")] == []
