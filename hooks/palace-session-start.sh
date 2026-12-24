#!/usr/bin/env bash
# SessionStart — one visible line about the palace: alive?, how big, what this
# project's wing holds, MCP bridge resolvable? (techempower-org/mempalace#423)
#
# Fleet check-in 2026-09-03: agents didn't know what the palace held ("had no
# idea a 2g wing with 84K drawers existed") or whether it was alive (two silent
# breakages in three weeks). Budget <500ms: one GET to the daemon's cached
# /status/fast route; falls back to the auto-query wing cache when the host is
# asleep. Never blocks the session.
set -u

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
# MEMPALACE_DIR names the operator's deploy tree, which is trusted
# configuration, but only as one existing absolute directory: a relative or
# colon-separated value would put the project directory back on sys.path, and
# the interpreter must be an absolute path for the same reason.
mempal_trusted_dir() {
    case "$1" in
        *:*) return 1 ;;
        /*) [ -d "$1" ] ;;
        *) return 1 ;;
    esac
}
mempal_absolute_path() {
    case "$1" in /*) return 0 ;; *) return 1 ;; esac
}
MEMPAL_SAFE_RUN='import sys
if sys.path and sys.path[0] == "": del sys.path[0]
import runpy
runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)'
INPUT=$(cat 2>/dev/null || true)
CWD=$(printf '%s' "$INPUT" | jq -r '.cwd // empty' 2>/dev/null); [ -n "$CWD" ] || CWD=$PWD
WING=$(basename "$CWD" | tr 'A-Z-' 'a-z_')
case "$WING" in jp|home) WING=jp;; esac

# Post-compaction re-injection (techempower-org/mempalace#449). A compaction
# keeps the session id and throws away the context, so auto-query's
# per-session suppression list is now hiding exactly the drawers the agent
# just lost — and the old branch here offered a pointer ("run mempalace
# wake-up"), which fleet evidence says agents never act on. Clear the list and
# inject the story itself. All of that lives in mempalace so this stays one
# call: it prints the whole SessionStart payload, or nothing, and exits 0.
if [ "$(printf '%s' "$INPUT" | jq -r '.source // empty' 2>/dev/null)" = "compact" ]; then
  MP_DIR="${MEMPALACE_DIR:-/home/jp/Projects/memorypalace}"
  MP_PY="${MEMPALACE_PYTHON:-$MP_DIR/.venv/bin/python3}"
  RECOVERY=""
  if mempal_trusted_dir "$MP_DIR" && mempal_absolute_path "$MP_PY"; then
    RECOVERY=$(printf '%s' "$INPUT" | PYTHONPATH="$MP_DIR" \
      "$MP_PY" -c "$MEMPAL_SAFE_RUN" mempalace.compact_recovery 2>/dev/null \
      || true)
  fi
  if [ -n "$RECOVERY" ]; then printf '%s\n' "$RECOVERY"; exit 0; fi
fi
# KEY and KCFG hold the key: drop any inherited export first, so assigning them
# never hands the key to curl's (or any child's) environment.
unset KEY KCFG
KEY="${PALACE_API_KEY:-}"
if [ -z "$KEY" ] && [ -r ~/.config/palace-daemon/env ]; then
  KEY=$(sed -n 's/^\(export \)\?PALACE_API_KEY=//p' ~/.config/palace-daemon/env | head -1 | tr -d "\"'")
fi
URL="${PALACE_DAEMON_URL:-http://familiar:8085}"
# The key goes to curl on stdin as one config line, never in argv (/proc/<pid>/cmdline is readable host-wide;
# the dt#601 class). The bash builtin printf writes it, so no process argv carries the key. Backslash and double
# quote are escaped for curl's config grammar. A key holding CR or LF (it could add config lines) or longer than
# 4096 bytes prints nothing and returns 1.
_pd_key_cfg(){
  local LC_ALL=C k=$1
  case $k in *$'\n'*|*$'\r'*) return 1 ;; esac
  [ "${#k}" -le 4096 ] || return 1
  k=${k//\\/\\\\}; k=${k//\"/\\\"}
  builtin printf 'header = "X-API-Key: %s"\n' "$k"
}
MCP_OK="✓"; command -v mempalace-mcp >/dev/null 2>&1 || MCP_OK="✗ mempalace-mcp not on PATH"
T0=$(date +%s%N)
# A refused key still probes (an open daemon answers without one), but the failure line says why.
KEY_REJECTED=0
KCFG=$(_pd_key_cfg "$KEY") || KEY_REJECTED=1
JSON=$(builtin printf '%s\n' "$KCFG" | curl -s -m 2 -K - "$URL/status/fast" 2>/dev/null || true)
MS=$(( ($(date +%s%N) - T0) / 1000000 ))
if printf '%s' "$JSON" | jq -e '.total_drawers' >/dev/null 2>&1; then
  # total, wing count, this wing's drawers, this wing's rank (0 = absent)
  IFS=$'\t' read -r TOTAL NWINGS N RANK < <(printf '%s' "$JSON" | jq -r --arg w "$WING" '
    (.wings | to_entries | sort_by(-.value)) as $r
    | [ .total_drawers, ($r|length), (.wings[$w] // 0), ((($r|map(.key)|index($w)) // -1) + 1) ] | @tsv')
  g() { numfmt --grouping "$1" 2>/dev/null || printf '%s' "$1"; }
  if [ "${N:-0}" -gt 0 ]; then
    WPART="wing $WING: $(g "$N") drawers (rank $RANK of $NWINGS)"
  else
    WPART="wing $WING: none yet — run mempalace wings --sort count to find related wings"
  fi
  LINE="✦ palace ✓ $(g "$TOTAL") drawers · $NWINGS wings · ${MS}ms · mcp $MCP_OK │ $WPART"
  CTX="palace: wing '$WING' — run \`mempalace wake-up --wing $WING\` for the L1 story; \`mempalace search \"<terms>\" --wing $WING --limit 3\` for facts; announce every query (✦ palace ← …)."
  printf '{"systemMessage":%s,"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":%s}}\n' \
    "$(printf '%s' "$LINE" | jq -Rs .)" "$(printf '%s' "$CTX" | jq -Rs .)"
else
  if [ "$KEY_REJECTED" = 1 ]; then
    LINE="✦ palace ✗ PALACE_API_KEY rejected (CR/LF or over 4096 bytes), no key sent; daemon unreachable at $URL (${MS}ms) · mcp $MCP_OK — fix the key, then check the palace host is awake (realm wol wake familiar)"
  else
    LINE="✦ palace ✗ daemon unreachable at $URL (${MS}ms) · mcp $MCP_OK — searches will fail until the palace host is awake (realm wol wake familiar)"
  fi
  printf '{"systemMessage":%s}\n' "$(printf '%s' "$LINE" | jq -Rs .)"
fi
exit 0
