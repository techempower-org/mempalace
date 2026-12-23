#!/usr/bin/env bash
# mempalace-search.sh — thin .sh shim demonstrating palace-daemon delegation
# for a non-hook use case (CLI search).
#
# See docs/fork-decisions/sh-shim-strategy.md for the broader rationale.
# This script exists as a copy-paste template for adding new delegating
# shims, not as a daily-driver search command — most users will hit the
# daemon through the mempalace MCP server or `mempalace search` CLI.
#
# Usage:
#   mempalace-search.sh <query> [limit]
#
# Examples:
#   mempalace-search.sh "pgvector cutover"
#   mempalace-search.sh "Claude Code hook timeout" 20
#
# Env:
#   PALACE_DAEMON_URL   default http://familiar:8085
#   PALACE_API_KEY      optional Bearer token; omitted from header if empty
#
# Exit codes:
#   0  daemon answered (results printed as JSON on stdout)
#   1  bad usage (missing query)
#   2  daemon unreachable or returned non-2xx
#
# Requires: curl, jq (optional; raw JSON if jq missing).

set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage: $0 <query> [limit]" >&2
    exit 1
fi

query="$1"
limit="${2:-5}"
daemon_url="${PALACE_DAEMON_URL:-http://familiar:8085}"
api_key="${PALACE_API_KEY:-}"

# Encode the query — daemon /search reads it from a query parameter.
# python3 is more portable than relying on jq for url-encoding.
encoded_query=$(python3 -c 'import urllib.parse, sys; print(urllib.parse.quote(sys.argv[1]))' "$query")

# The key goes to curl on stdin as one config line, never in argv (/proc/<pid>/cmdline is readable host-wide;
# the dt#601 class). The bash builtin printf writes it; backslash and double quote are escaped for curl's
# config grammar; a key holding CR or LF, or longer than 4096 bytes, is refused.
_auth_cfg(){
  local LC_ALL=C k=$1
  case $k in *$'\n'*|*$'\r'*) return 1 ;; esac
  [ "${#k}" -le 4096 ] || return 1
  k=${k//\\/\\\\}; k=${k//\"/\\\"}
  builtin printf 'header = "Authorization: Bearer %s"\n' "$k"
}
auth_cfg=""
if [ -n "$api_key" ]; then
    auth_cfg=$(_auth_cfg "$api_key") || {
        echo "PALACE_API_KEY holds CR/LF or is over 4096 bytes; refusing to send it" >&2
        exit 1
    }
fi

# --fail makes curl exit non-zero on 4xx/5xx; -s silences progress;
# --max-time keeps a stuck daemon from hanging the caller.
response=$(builtin printf '%s\n' "$auth_cfg" | curl -sS --fail --max-time 10 -K - \
    "${daemon_url}/search?q=${encoded_query}&limit=${limit}" 2>&1) || {
    echo "palace-daemon unreachable at ${daemon_url}: ${response}" >&2
    exit 2
}

if command -v jq >/dev/null 2>&1; then
    echo "$response" | jq .
else
    echo "$response"
fi
