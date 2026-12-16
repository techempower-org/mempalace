"""Importing mempalace turns ONNX Runtime's 1DS telemetry off before ONNX Runtime loads.

Checked in a fresh interpreter, since the variable only matters when ONNX
Runtime starts.
"""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

PROBE = (
    "import os, sys, mempalace; "
    "print(os.environ.get('ORT_DISABLE_TELEMETRY'), 'onnxruntime' in sys.modules)"
)


def _probe(env_value=None):
    env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    if env_value is not None:
        env["ORT_DISABLE_TELEMETRY"] = env_value
    out = subprocess.run(
        [sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, check=True
    )
    return out.stdout.split()


def test_import_disables_onnxruntime_telemetry_before_it_loads():
    value, loaded = _probe()
    assert value == "1"
    assert loaded == "False"  # set before anything imported onnxruntime


def test_an_exported_value_wins():
    value, _ = _probe("0")
    assert value == "0"


# The value ONNX Runtime reads is the one in the environment when it is first
# imported. A meta-path finder records it at that moment, in a fresh
# interpreter; then mempalace is imported and onnxruntime is loaded by the
# package's own code (embedding.py's provider probe) or by chromadb's default
# ONNX embedder.
RECORD_AT_FIRST_IMPORT = """
import importlib.abc, os, sys
seen = []
class Rec(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "onnxruntime" and not seen:
            seen.append(os.environ.get("ORT_DISABLE_TELEMETRY"))
        return None
sys.meta_path.insert(0, Rec())
import mempalace
LOAD
assert "onnxruntime" in sys.modules, "onnxruntime was never imported"
print(seen[0] if seen else "NO-IMPORT")
"""
LOADERS = {
    "embedding.py": "from mempalace.embedding import _resolve_providers; _resolve_providers('cpu')",
    "chromadb": "from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2; ONNXMiniLM_L6_V2()",
}

needs_ort = pytest.mark.skipif(
    importlib.util.find_spec("onnxruntime") is None, reason="onnxruntime is not installed"
)


def _value_at_first_import(loader, env_value=None):
    env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    if env_value is not None:
        env["ORT_DISABLE_TELEMETRY"] = env_value
    code = RECORD_AT_FIRST_IMPORT.replace("LOAD", LOADERS[loader])
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-2000:]
    return out.stdout.split()[-1]


@needs_ort
@pytest.mark.parametrize("loader", sorted(LOADERS))
def test_onnxruntime_sees_telemetry_off_when_it_first_loads(loader):
    assert _value_at_first_import(loader) == "1"


@needs_ort
def test_an_exported_value_is_what_onnxruntime_sees():
    assert _value_at_first_import("embedding.py", "0") == "0"


# The variable is the opt-out for 1DS (ONNX Runtime 1.29+). The pin keeps the
# installed runtime on a release before it, and the lock is what a deployment
# installs, so a version past 1.28 takes a review, never a resolver's choice.
ROOT = Path(__file__).resolve().parent.parent
PIN = re.compile(r"onnxruntime\s*==\s*([0-9.]+)\s*;\s*(.+)$")


def _version(v):
    return tuple(int(p) for p in v.split(".")[:3])


def test_onnxruntime_is_pinned_below_the_1ds_releases():
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "dependencies"
    ]
    named = [d for d in deps if re.match(r"onnxruntime\b(?!-)", d)]
    assert named, "onnxruntime is not pinned in [project] dependencies"
    pins = [PIN.match(d) for d in named]
    assert all(pins), f"not an exact pin with a marker: {named}"
    assert all(_version(m.group(1)) < (1, 29, 0) for m in pins), named
    assert sorted(m.group(2).strip() for m in pins) == [
        "python_version < '3.11'",
        "python_version >= '3.11'",
    ], named


def test_the_lock_resolves_onnxruntime_below_the_1ds_releases():
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = [p["version"] for p in lock["package"] if p["name"] == "onnxruntime"]
    assert versions, "no onnxruntime in uv.lock"
    assert all(_version(v) < (1, 29, 0) for v in versions), versions
