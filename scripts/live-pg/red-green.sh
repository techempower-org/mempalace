#!/usr/bin/env bash
# red-green.sh — a live postgres test, green at a fix and red at its base, against one throwaway database.
#
# Clones this repository at both refs into a temporary directory (the working tree is never read or changed), runs
# <test-path> at <fix-ref>, then copies the fix's version of <test-path> onto <base-ref> and runs it there, or only the
# given test ids. The fix must pass and the base must fail. Both runs share one database from with-postgres.sh.
#
# Usage:
#   scripts/live-pg/red-green.sh <fix-ref> <base-ref> <test-path> [<test-id>...]
#   scripts/live-pg/red-green.sh HEAD origin/main tests/test_backends_postgres.py \
#       tests/test_backends_postgres.py::test_the_new_case
#
# Environment:
#   PYTHON  interpreter with the dev and postgres extras (default: this repository's .venv/bin/python, else python3);
#           each clone is put first on PYTHONPATH, so its own code is what runs
#   and the LIVE_PG_* variables of with-postgres.sh
#
# Exit: 0 when the fix passes and the base fails; 1 when either does not; 2 on bad usage; 3-7 as with-postgres.sh.
set -u

if [ $# -lt 3 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    sed -n '2,/^set -u/p' "$0" | sed 's/^# \{0,1\}//; /^set -u/d'
    [ $# -lt 3 ] && [ "${1:-}" != "-h" ] && [ "${1:-}" != "--help" ] && exit 2
    exit 0
fi

here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel) || exit 2
fix=$(git -C "$repo" rev-parse --verify "$1^{commit}") || exit 2
base=$(git -C "$repo" rev-parse --verify "$2^{commit}") || exit 2
test_path=$3
shift 3

if [ -z "${PYTHON:-}" ]; then
    if [ -x "$repo/.venv/bin/python" ]; then PYTHON=$repo/.venv/bin/python; else PYTHON=python3; fi
fi
export PYTHON

work=$(mktemp -d "${TMPDIR:-/tmp}/mempalace-red-green.XXXXXX") || exit 2
trap 'rm -rf "$work"' EXIT
for pair in "fix:$fix" "base:$base"; do
    tag=${pair%%:*}
    git clone -q --no-checkout "$repo" "$work/$tag" || exit 2
    git -C "$work/$tag" checkout -q --detach "${pair#*:}" || exit 2
    echo "$tag clone at ${pair#*:}"
done
[ -f "$work/fix/$test_path" ] || { echo "red-green: $test_path is not in the fix" >&2; exit 2; }
mkdir -p "$(dirname "$work/base/$test_path")"
cp "$work/fix/$test_path" "$work/base/$test_path"

# the inner script runs with TEST_POSTGRES_DSN set; its arguments are the clones, the test path and the ids
inner=$(cat <<'EOF'
set -u
work=$1; test_path=$2; shift 2
export PYTHONDONTWRITEBYTECODE=1
echo "=== fix: $test_path"
(cd "$work/fix" && PYTHONPATH="$work/fix" "$PYTHON" -m pytest -q -p no:cacheprovider "$test_path")
fix_rc=$?
echo "fix_rc=$fix_rc"
echo "=== base (the red): ${*:-$test_path}"
(cd "$work/base" && PYTHONPATH="$work/base" "$PYTHON" -m pytest -q -p no:cacheprovider "${@:-$test_path}")
base_rc=$?
echo "base_rc=$base_rc (non-zero is the red)"
[ "$fix_rc" -eq 0 ] && [ "$base_rc" -ne 0 ]
EOF
)
"$here/with-postgres.sh" bash -c "$inner" red-green "$work" "$test_path" "$@"
