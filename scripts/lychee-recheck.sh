#!/usr/bin/env bash
# lychee-recheck.sh: the two steps around lint-docs.yml's second lychee run (#547).
#
#   lychee-recheck.sh list   EXIT_CODE REPORT OUT_LIST [WAIT_SECONDS]
#   lychee-recheck.sh verify EXIT_CODE OUT_LIST REPORT
#
# The first lychee run checks every doc and never fails the job by itself. `list` reads its JSON report (lychee 0.24,
# --verbose) and writes the remote URLs that failed or timed out to OUT_LIST, one per line, unique, then waits. The
# second run rechecks only those, once, with its own JSON report, and `verify` passes only if that run exited 0 AND
# every listed URL is in its success_map. A third-party 5xx or timeout that clears in a minute or two no longer turns
# an unrelated PR's gate red; a broken link fails both runs and still does.
#
# `list`, by the first run's EXIT_CODE:
#   0      nothing failed: an empty OUT_LIST, `recheck=no` to $GITHUB_OUTPUT, exit 0
#   2      link failures: the list above, from error_map and timeout_map (fail_map on lychee before 0.15)
# The workflow skips the recheck and verify steps only on an explicit `recheck=no`, which only the EXIT_CODE 0 path
# writes; any other outcome that lets the job go on runs them, and verify fails closed on an empty or missing list.
#   other  lychee itself failed (1 runtime error, 3 config error): exit 1, no recheck
# Every path below fails closed (exit 1, OUT_LIST left empty):
#   - the report is unreadable or has no error map;
#   - an entry's url is missing, not a string, empty, or holds whitespace;
#   - a failed URL is not http(s): a local file or fragment does not fail transiently, so it is not rechecked;
#   - the list is empty although EXIT_CODE says links failed;
#   - any step of building the list fails. The list is built in a temp file and published only when complete.
set -uo pipefail

die() { echo "lychee-recheck: $*" >&2; exit 1; }

# The URLs of every entry in the named maps, one per line; exit 1 if a map is not an object of arrays or an entry's
# url is not a non-empty string without whitespace (jq's .url also errors on an entry that is not an object).
urls_of() { # <report> <jq array of map names>
  jq -r --argjson maps "$2" '
    def entries($m):
      if $m == null then []
      elif ($m | type) == "object" and ([$m[] | type == "array"] | all) then [$m[][]]
      else error("map") end;
    [ $maps[] as $k | entries(.[$k]) ] | add // []
    | .[] | .url
    | if (type == "string") and (length > 0) and (test("\\s") | not) then . else error("url") end' "$1"
}

list() {
  local code="${1-}" report="${2-}" out="${3:?usage: lychee-recheck.sh list EXIT_CODE REPORT OUT_LIST [WAIT]}"
  local wait_s="${4:-120}" tmp n bad rc
  : > "$out" || die "cannot write $out"
  case "$code" in
    0) if [ -n "${GITHUB_OUTPUT:-}" ]; then
         echo "recheck=no" >> "$GITHUB_OUTPUT" || die "cannot write GITHUB_OUTPUT"
       fi
       echo "lychee-recheck: the first run passed; nothing to recheck"; return 0 ;;
    2) ;;
    *) die "the first run failed with exit '$code' (not a link failure); no recheck" ;;
  esac
  jq -e '(.error_map // .fail_map) | type == "object"' "$report" > /dev/null 2>&1 \
    || die "no error map in $report"
  tmp=$(mktemp) || die "mktemp failed"
  trap 'rm -f "$tmp"' RETURN
  urls_of "$report" '["error_map","fail_map","timeout_map"]' > "$tmp.raw" 2>/dev/null \
    || { rm -f "$tmp.raw"; die "a failed entry in $report has no usable url"; }
  sort -u "$tmp.raw" > "$tmp" || { rm -f "$tmp.raw"; die "sorting the failed URLs failed"; }
  rm -f "$tmp.raw"
  n=$(grep -c . "$tmp") || n=0
  [ "$n" -gt 0 ] || die "the first run reported link failures but $report lists none"
  # grep: 0 = some non-http line, 1 = none (count 0), anything else = grep itself failed.
  bad=$(grep -cvE '^https?://' "$tmp"); rc=$?
  case "$rc" in 0|1) ;; *) die "checking the URL schemes failed (grep exit $rc)" ;; esac
  if [ "$bad" -gt 0 ]; then
    echo "lychee-recheck: $bad failed link(s) are not http(s); local links do not fail transiently:" >&2
    grep -vE '^https?://' "$tmp" >&2
    die "no recheck"
  fi
  cp "$tmp" "$out" || { : > "$out"; die "cannot publish $out"; }
  echo "lychee-recheck: $n URL(s) failed the first run; rechecking them once after ${wait_s}s:"
  cat "$out"
  sleep "$wait_s"
}

verify() {
  local code="${1-}" list="${2-}" report="${3-}" n missing rc okf
  [ "$code" = 0 ] || die "the recheck run exited '$code'"
  [ -r "$list" ] || die "cannot read $list"
  n=$(grep -c . "$list") || n=0
  [ "$n" -gt 0 ] || die "$list is empty; nothing was rechecked"
  okf=$(mktemp) || die "mktemp failed"
  trap 'rm -f "$okf"' RETURN
  urls_of "$report" '["success_map"]' > "$okf" 2>/dev/null || die "cannot read success_map from $report"
  # grep -v: 0 = some listed URL is not in success_map, 1 = every one is, anything else = grep itself failed.
  missing=$(grep -vxF -f "$okf" "$list"); rc=$?
  case "$rc" in
    1) echo "lychee-recheck: all $n URL(s) answered on the recheck" ;;
    0) echo "lychee-recheck: the recheck did not report these as successful:" >&2
       printf '%s\n' "$missing" >&2
       die "fail" ;;
    *) die "comparing the list with success_map failed (grep exit $rc)" ;;
  esac
}

mode="${1-}"; shift || true
case "$mode" in
  list) list "$@" ;;
  verify) verify "$@" ;;
  *) die "usage: lychee-recheck.sh list|verify ..." ;;
esac
