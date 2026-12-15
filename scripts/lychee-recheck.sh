#!/usr/bin/env bash
# lychee-recheck.sh EXIT_CODE JSON_REPORT OUT_LIST [WAIT_SECONDS]
#
# Between lint-docs.yml's two lychee runs (#547). The first run checks every doc and never fails the job by itself;
# this step reads its JSON report, writes the URLs that failed to OUT_LIST (one per line, unique) and waits, so the
# second run rechecks only those, once. A third-party 5xx or timeout that clears in a minute or two no longer turns an
# unrelated PR's gate red; a broken link fails both runs and still does.
#
# EXIT_CODE is the first run's exit code (lychee-action's exit_code output):
#   0        nothing failed: writes an empty OUT_LIST, exit 0 (the recheck step is skipped)
#   2        link failures: the recheck path above
#   other    lychee itself failed (1 runtime error, 3 config error): exit 1, no recheck
# Fails closed (exit 1) when the report is unreadable, or lists no failing URL although EXIT_CODE says links failed.
# Reads `error_map` (lychee 0.15 and later) or `fail_map` (earlier).
set -uo pipefail
out="${3:?usage: lychee-recheck.sh EXIT_CODE JSON_REPORT OUT_LIST [WAIT_SECONDS]}"
: > "$out" || { echo "lychee-recheck: cannot write $out" >&2; exit 1; }
code="${1-}"
report="${2-}"
wait_s="${4:-120}"
case "$code" in
  0) echo "lychee-recheck: the first run passed; nothing to recheck"; exit 0 ;;
  2) ;;
  *) echo "lychee-recheck: the first run failed with exit $code (not a link failure); no recheck" >&2; exit 1 ;;
esac

urls=$(jq -r '(.error_map // .fail_map) as $m
  | if ($m | type) == "object" then $m | to_entries[] | .value[] | .url else error("no error map") end' "$report" 2>/dev/null) \
  || { echo "lychee-recheck: cannot read failing URLs from $report" >&2; exit 1; }
printf '%s\n' "$urls" | grep -v '^[[:space:]]*$' | sort -u > "$out"
n=$(grep -c . "$out")
if [ "$n" -eq 0 ]; then
  echo "lychee-recheck: the first run reported link failures but $report lists none" >&2
  exit 1
fi
echo "lychee-recheck: $n URL(s) failed the first run; rechecking them once after ${wait_s}s:"
cat "$out"
sleep "$wait_s"
