#!/bin/bash
# MemPalace SessionEnd Hook — thin wrapper calling the Python CLI.
#
# Claude Code documents a default SessionEnd hook timeout of 1.5s, and
# "timeouts set on plugin-provided hooks do not raise the budget"
# (https://code.claude.com/docs/en/hooks). A cold `mempalace` start alone
# exceeds 1.5s, so the final mine must NOT run in the foreground — it would be
# killed before it saved anything. Unlike the foreground Stop/PreCompact plugin
# wrappers, this one backgrounds the hook and returns immediately; the detached
# child finishes the save after the session has exited. All logic lives in
# mempalace.hooks_cli for cross-harness extensibility.
# Hooks run in the user's project directory, which may be an untrusted checkout.
# `python -m` and `python -c` put that directory first on sys.path, so a
# mempalace/ or mempalace.py there would run instead of the installed package
# (upstream 6b828093). PYTHONSAFEPATH stops that on Python 3.11+ for this hook
# and every child; the launcher also drops the empty entry `-c` adds, which
# covers 3.10. It runs the module named by its first argument, with the rest
# as that module's argv. The working directory itself stays put.
export PYTHONSAFEPATH=1
# PYTHONSAFEPATH covers only the entry Python adds itself: an empty or
# relative PYTHONPATH component names the project directory too (an empty one
# is resolved to the absolute cwd), and so does an absolute one that is the
# cwd under another spelling (`$PWD`, a symlink). Python normalizes entries
# lexically, so `$PWD/missing/..` is the cwd although `missing` does not
# exist: a component with a `.` or `..` segment goes too. Keep only absolute,
# dot-free components that are not the working directory.
mempal_absolute_pythonpath() {
    local kept="" part rest="${PYTHONPATH-}:"
    while [ -n "$rest" ]; do
        part="${rest%%:*}"
        rest="${rest#*:}"
        case "$part" in
            */.|*/./*|*/..|*/../*) ;;
            /*) [ "$part" -ef . ] || kept="${kept:+$kept:}$part" ;;
        esac
    done
    if [ -n "$kept" ]; then export PYTHONPATH="$kept"; else unset PYTHONPATH; fi
}
mempal_absolute_pythonpath
MEMPAL_SAFE_RUN='import sys
if sys.path and sys.path[0] == "": del sys.path[0]
import runpy
runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)'
MEMPAL_SAFE_PROBE='import sys
if sys.path and sys.path[0] == "": del sys.path[0]
import mempalace'

run_mempalace_hook() {
  if command -v mempalace >/dev/null 2>&1; then
    exec mempalace hook run "$@"
  fi

  MEMPAL_PYTHON_BIN="${MEMPAL_PYTHON:-}"
  if [ -z "$MEMPAL_PYTHON_BIN" ] || [ ! -x "$MEMPAL_PYTHON_BIN" ]; then
    MEMPAL_PYTHON_BIN="$(command -v python3 2>/dev/null || echo python3)"
  fi
  if "$MEMPAL_PYTHON_BIN" -c "$MEMPAL_SAFE_PROBE" >/dev/null 2>&1; then
    exec "$MEMPAL_PYTHON_BIN" -c "$MEMPAL_SAFE_RUN" mempalace hook run "$@"
  fi

  if command -v python >/dev/null 2>&1 && python -c "$MEMPAL_SAFE_PROBE" >/dev/null 2>&1; then
    exec python -c "$MEMPAL_SAFE_RUN" mempalace hook run "$@"
  fi

  echo "MemPalace hook error: could not find a runnable mempalace command or module" >&2
  exit 1
}

# Capture stdin (the SessionEnd JSON) before backgrounding — the parent's
# stdin is gone once we return. Forward it to the detached worker, which runs
# the final mine on its own time and outlives this process.
payload="$(cat)"
(
  printf '%s' "$payload" | run_mempalace_hook --hook session-end --harness "${MEMPALACE_HOOK_HARNESS:-claude-code}"
) >/dev/null 2>&1 </dev/null &
disown 2>/dev/null || true

# Return immediately so the harness never blocks on session exit.
printf '{}'
