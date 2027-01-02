#!/usr/bin/env bash
# install-render-drift-timer.sh: install scripts/render-drift-pr.sh as an hourly systemd user timer, or update it.
#
#   scripts/install-render-drift-timer.sh [--dry-run]
#
# On the host that runs the palace daemon, and nowhere else: it refuses a host without the daemon's environment, and
# one whose short name is a line of ~/.config/mempalace-render/not-on-hosts (the names stay out of this repository).
#
# The timer only REPORTS (see RENDER_DRIFT_MODE in the script): it needs no login, and this installer looks for none.
# For pull requests, put a token that can push a branch and open a pull request on this repository, and nothing else,
# in ~/.config/mempalace-render/gh-token (mode 0600, directory 0700), and set RENDER_DRIFT_MODE=pr in a drop-in. The
# script refuses a token file that other accounts could reach. Neither program ever writes that file.
#
# The scripts are COPIED out of the checkout: a shell script must not be rewritten while it runs. Run this again after
# they change. --dry-run prints the steps and does none. Needs git, flock and a python3 with yaml. Without
# `loginctl enable-linger` the timer runs only while the account is logged in.
# Remove: systemctl --user disable --now mempalace-render-drift.timer, then delete the files named below.
set -euo pipefail

usage() { echo "usage: install-render-drift-timer.sh [--dry-run]" >&2; exit 2; }
dry=0
case "${1-}" in
    "") ;;
    --dry-run) dry=1 ;;
    *) usage ;;
esac
[ $# -le 1 ] || usage

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
lib=$HOME/.local/share/mempalace-render-drift
units=$HOME/.config/systemd/user
refuse() { echo "not installed: $*" >&2; exit 1; }

[ -e "$HOME/.local/share/palace-daemon/venv/bin/python" ] || refuse "this is not the palace host"
conf=$HOME/.config/mempalace-render
keep_off=$conf/not-on-hosts
# a list that is there but cannot be read refuses, also when it, or the directory it is in, is a link to nowhere
if [ -e "$conf" ] || [ -L "$conf" ]; then
    [ -d "$conf" ] && [ -x "$conf" ] || refuse "not-on-hosts cannot be read"
fi
if [ -e "$keep_off" ] || [ -L "$keep_off" ]; then
    here=$(hostname -s)
    rc=0
    grep -qixF -- "${here:?no host name}" "$keep_off" || rc=$?
    case $rc in
        0) refuse "this host is named in not-on-hosts" ;;
        1) ;;
        *) refuse "not-on-hosts cannot be read" ;;
    esac
fi
for tool in git flock systemctl python3; do
    command -v "$tool" > /dev/null || refuse "missing: $tool"
done
# as the unit will: on its PATH, and without what is installed in the account's home
env HOME=/nonexistent PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin" python3 -c 'import yaml' 2> /dev/null \
    || refuse "the unit's python3 has no yaml"
python3 -I "$root/scripts/render_drift_gh.py" where "${RENDER_DRIFT_TOKEN_FILE:-$HOME/.config/mempalace-render/gh-token}" \
    || refuse "the token's place"

run() {
    if [ "$dry" = 1 ]; then echo "would run: $*"; else "$@"; fi
}
run install -D -m 755 "$root/scripts/render-drift-pr.sh" "$lib/render-drift-pr.sh"
run install -D -m 644 "$root/scripts/render_drift_gh.py" "$lib/render_drift_gh.py"
for unit in mempalace-render-drift.service mempalace-render-drift.timer; do
    run install -D -m 644 "$root/deploy/systemd/$unit" "$units/$unit"
done
run systemctl --user daemon-reload
run systemctl --user enable --now mempalace-render-drift.timer
