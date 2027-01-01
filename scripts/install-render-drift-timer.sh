#!/usr/bin/env bash
# install-render-drift-timer.sh: install scripts/render-drift-pr.sh as an hourly systemd user timer, or update it.
#
#   scripts/install-render-drift-timer.sh [--dry-run]
#
# The script is COPIED out of the checkout: it resets its own clone to main on every run, and a shell script must not
# be rewritten while it runs. Run this again after the script changes. --dry-run prints the steps and does none.
#
# Needs: git with a user.name and user.email, uv, and a `gh` login that can push a branch and open a pull request
# (contents and pull requests, write, on this repository; nothing else). Without `loginctl enable-linger` the timer
# runs only while the account is logged in.
# Remove: systemctl --user disable --now mempalace-render-drift.timer, then delete the three files named below.
set -euo pipefail

dry=0
case "${1-}" in
    "") ;;
    --dry-run) dry=1 ;;
    *) echo "usage: install-render-drift-timer.sh [--dry-run]" >&2; exit 2 ;;
esac
[ $# -le 1 ] || { echo "usage: install-render-drift-timer.sh [--dry-run]" >&2; exit 2; }

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
lib=$HOME/.local/share/mempalace-render-drift
units=$HOME/.config/systemd/user

for tool in git gh uv flock systemctl; do
    command -v "$tool" > /dev/null || { echo "missing: $tool" >&2; exit 1; }
done
gh auth status > /dev/null 2>&1 || { echo "gh is not logged in" >&2; exit 1; }
git -c user.useConfigOnly=true var GIT_COMMITTER_IDENT > /dev/null 2>&1 || { echo "git has no user.name and user.email" >&2; exit 1; }

run() {
    if [ "$dry" = 1 ]; then echo "would run: $*"; else "$@"; fi
}
run install -D -m 755 "$root/scripts/render-drift-pr.sh" "$lib/render-drift-pr.sh"
for unit in mempalace-render-drift.service mempalace-render-drift.timer; do
    run install -D -m 644 "$root/deploy/systemd/$unit" "$units/$unit"
done
run systemctl --user daemon-reload
run systemctl --user enable --now mempalace-render-drift.timer
