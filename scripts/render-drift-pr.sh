#!/usr/bin/env bash
# render-drift-pr.sh: are main's rendered docs behind? Say so in a CHECK line, or open one pull request that fixes it.
#
# A pull request carries only its entry in docs/fork-changes/, with `commit: HEAD`. After the merge the sha has to be
# resolved and FORK_CHANGELOG.md, the README table and llms-full.txt rendered again. .github/workflows/
# render-fork-docs.yml does that on main; this looks after it without Actions, from a timer. It renders the API
# reference pages too: a docstring that was merged without them fails the strict check.
#
#   scripts/render-drift-pr.sh [--dry-run]
#
# --dry-run pushes nothing, opens no pull request and writes no CHECK line. It still fetches, renders and (in pr mode)
# checks and commits, in its own clone.
#
# RENDER_DRIFT_MODE:
#   report  (default) Render, and write one line to ~/.local/state/checks/mempalace-render-drift.line:
#               CHECK mempalace-render-drift <ok|warn|fail> · <fact> · <next>
#           Nothing is pushed, gh is never run, and the token file is not touched.
#   pr      Also open or update ONE docs(generated) pull request. It needs a token that can push a branch and open a
#           pull request on this repository and nothing else, in a file of its own (RENDER_DRIFT_TOKEN_FILE, default
#           ~/.config/mempalace-render/gh-token). Without that file it refuses. It also needs uv, and on PATH the
#           python that .python-version names (python3.12): uv may not fetch one here, and does not see those it keeps
#           in the account's home.
#
# The account's own logins are never used, in either mode: no GH_TOKEN or GITHUB_TOKEN from the environment, no gh
# login, no git credential, no ssh. Fetching needs none. This script never holds the token: render_drift_gh.py, beside
# it, checks the file and hands the token to the one gh process that needs it. main's own scripts run without it, and
# with an empty home.
#
# It works in a clone of its own, which it resets hard on every run: it refuses any other checkout. It fetches first
# and uses main's literal sha, because against a stale origin/main every newer entry reads as "not an ancestor".
# All branches are fetched: the docs name commits that only other branches hold.
#
# In pr mode it pushes only what the strict scripts/check-docs.sh passes, only the rendered files, and only with a
# lease on the branch head it saw, which must be a commit it noted before it pushed it ($CLONE.pushed): a title
# proves nothing. It pushes nothing when the open branch already has the same content, so a main that
# moved for other reasons does not void a review. It never merges and never writes main.
#
# Exit: 0 it ran (the line says what it found; in pr mode the pull request is open and current); 1 something is wrong,
# nothing half-done is left that the next run does not finish; 2 usage.
#
# More settings (environment): RENDER_DRIFT_CLONE, the clone (~/.cache/mempalace-render-drift/repo); RENDER_DRIFT_BIN,
# a directory with a python to use (default: python3 for a report, which needs yaml only; for a pull request a venv
# beside the clone with the dev extra, made with uv and refreshed when pyproject.toml changes); RENDER_DRIFT_REPO and
# RENDER_DRIFT_REMOTE.
set -euo pipefail
umask 077

BRANCH=docs/generated-refresh
RENDERED=(docs/fork-changes FORK_CHANGELOG.md README.md website/public/llms-full.txt website/reference/python-api
    website/.vitepress/api-sidebar.json)
REPO=${RENDER_DRIFT_REPO:-techempower-org/mempalace}
REMOTE=${RENDER_DRIFT_REMOTE:-https://github.com/$REPO.git}
CLONE=${RENDER_DRIFT_CLONE:-$HOME/.cache/mempalace-render-drift/repo}
MODE=${RENDER_DRIFT_MODE:-report}
NAME=mempalace-render-drift
LINES=$HOME/.local/state/checks
export RENDER_DRIFT_TOKEN_FILE=${RENDER_DRIFT_TOKEN_FILE:-$HOME/.config/mempalace-render/gh-token}
RENDER_DRIFT_HELPER=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/render_drift_gh.py
export RENDER_DRIFT_HELPER

usage() { echo "usage: [RENDER_DRIFT_MODE=report|pr] render-drift-pr.sh [--dry-run]" >&2; exit 2; }
dry=0
case "${1-}" in
    "") ;;
    --dry-run) dry=1 ;;
    *) usage ;;
esac
[ $# -le 1 ] || usage

say() { echo "render-drift: $*"; }
why="it stopped early"
# die <fact for the line> [<detail for the log>]: the line names no path
die() { why=$1; echo "render-drift: $1${2:+: $2}" >&2; exit 1; }
line() {
    local text="CHECK $NAME $1 · $2 · $3"
    echo "$text"
    [ "$dry" = 0 ] || return 0
    mkdir -p "$LINES"
    printf '%s\n' "$text" > "$LINES/$NAME.line.tmp"
    mv -fT "$LINES/$NAME.line.tmp" "$LINES/$NAME.line"
}
run=''
finish() {
    local rc=$?
    trap - EXIT
    [ -z "$run" ] || rm -rf "${run:?}"
    # an old ok line must not stand for a run that saw nothing
    [ "$rc" = 0 ] || line fail "$why" "read the journal of $NAME.service" || true
    [ "$rc" = 0 ] || exit 1
    exit 0
}
trap finish EXIT
# without these bash leaves with the status of the last command, which may be 0
trap 'why="it was stopped"; exit 1' HUP INT TERM
case $MODE in report | pr) ;; *) die "RENDER_DRIFT_MODE is neither report nor pr" ;; esac

# ── no ambient login, no trace that prints one, no other repository ──────
unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN SSH_ASKPASS
# GIT_DIR and its like would have the hard reset below done in someone's checkout
for name in ${!GIT_@}; do
    case $name in GIT_AUTHOR_* | GIT_COMMITTER_*) ;; *) unset "$name" ;; esac
done
export GIT_TERMINAL_PROMPT=0
helper() { python3 -I "$RENDER_DRIFT_HELPER" "$@"; }
if [ "$MODE" = pr ]; then
    helper check || die "the token file cannot be used"
    # never an identity made up from the host name: the commit is public
    git -c user.useConfigOnly=true var GIT_COMMITTER_IDENT > /dev/null || die "git has no user.name and user.email"
fi

mkdir -p "$(dirname "$CLONE")"
# before anything in it is opened: whoever can write it could have put a link there
helper private "$(dirname "$CLONE")" || die "the work directory is not private"
exec 9> "$CLONE.lock"
flock -n 9 || { say "another run holds the lock; nothing done"; trap - EXIT; exit 0; }
run=$CLONE.run
rm -rf "${run:?}"
mkdir "$run" "$run/home" "$run/no-gh"
export GH_CONFIG_DIR=$run/home
printf '#!/bin/sh\necho "gh: not available here" >&2\nexit 1\n' > "$run/no-gh/gh"
chmod 700 "$run/no-gh/gh"
# git towards GitHub: none of the account's settings (an insteadOf can lead to ssh), helpers or netrc
remote_git() { HOME=$run/home XDG_CONFIG_HOME=$run/home GIT_CONFIG_NOSYSTEM=1 git -c credential.helper= "$@"; }
# main's own code: a gh or git it calls by its full path finds no login either. Not a wall: it is the same account.
mains() { env -u RENDER_DRIFT_TOKEN_FILE HOME="$run/home" XDG_CONFIG_HOME="$run/home" "$@"; }

# ── the clone, at the real main ──────────────────────────────────────────
if [ ! -e "$CLONE" ]; then
    # marked before it has its name: a run killed in between leaves nothing that reads as someone else's checkout
    rm -rf "${CLONE:?}.new"
    git init -q "$CLONE.new"
    touch "$CLONE.new/.git/render-drift-clone"
    mv -T "$CLONE.new" "$CLONE"
fi
[ -f "$CLONE/.git/render-drift-clone" ] || die "the clone is not one this script made; it would be reset hard" "$CLONE"
cd "$CLONE"
why="the locks of a killed run could not be removed"
# a git that was killed leaves them, and the next one stops at them. None is in use: this run holds the clone's lock,
# and a git an earlier run started would hold it still.
find .git -name '*.lock' -type f -delete
why="main could not be fetched"
remote_git fetch --quiet --prune --no-tags "$REMOTE" '+refs/heads/*:refs/remotes/origin/*'
main=$(git rev-parse --verify 'refs/remotes/origin/main^{commit}')
old=$(git rev-parse --quiet --verify "refs/remotes/origin/$BRANCH^{commit}" || true)
why="main could not be checked out"
git checkout --quiet --force --detach "$main"
git clean -ffdq

# ── a python that can render (and, for a pull request, check) ────────────
why="there is no python to render with"
if [ -n "${RENDER_DRIFT_BIN:-}" ]; then
    python=$RENDER_DRIFT_BIN/python
elif [ "$MODE" = report ]; then
    python=python3
    mains "$python" -c 'import yaml' || die "python3 has no yaml"
else
    venv=$CLONE.venv python=$CLONE.venv/bin/python
    want=$(sha256sum < pyproject.toml)
    if [ "$(cat "$venv/render-drift-stamp" 2>/dev/null || true)" != "$want" ]; then
        say "installing the dev extra"
        # a python uv fetched would be in that home, which is gone after the run
        UV_PYTHON_DOWNLOADS=never mains uv venv --quiet --clear "$venv"
        mains uv pip install --quiet --python "$python" -e ".[dev]"
        printf '%s\n' "$want" > "$venv/render-drift-stamp"
    fi
fi
export PYTHONPATH="$CLONE" PYTHONDONTWRITEBYTECODE=1
# main's own scripts try gh as a cross-check and do without it; they get none
case $python in */*) tools=$run/no-gh:${python%/*}:$PATH ;; *) tools=$run/no-gh:$PATH ;; esac

# ── resolve and render ───────────────────────────────────────────────────
for step in maintain-fork-changes render-docs render-llms-full render-api-docs; do
    PATH=$tools mains "$python" "scripts/$step.py" || die "scripts/$step.py failed at ${main:0:12}"
done
why="the render could not be compared"
git add -- "${RENDERED[@]}"
stray=$(git status --porcelain | grep -v '^[AMDR]  ' || true)
[ -z "$stray" ] || die "the render touched files it should not" "$stray"
files=$(git diff --cached --name-only | wc -l)
if [ "$files" = 0 ]; then
    line ok "no drift at ${main:0:12}" "nothing to do"
    exit 0
fi
if [ "$MODE" = report ]; then
    line warn "main ${main:0:12} drifted: $files files" "render and open one docs(generated) pull request"
    exit 0
fi

# ── is a pull request open? ──────────────────────────────────────────────
# Only branches of this repository count: anyone can open one from a fork with the same title and branch name.
open=$(helper gh api --paginate "repos/$REPO/pulls?state=open&base=main&per_page=100") || die "cannot list the pull requests"
found=$(python3 -I -c '
import json, sys
repo, branch = sys.argv[1:]
text, at, dec = sys.stdin.read().strip(), 0, json.JSONDecoder()
while at < len(text):  # one array per page
    page, at = dec.raw_decode(text, at)
    while at < len(text) and text[at].isspace():
        at += 1
    for pr in page:
        if (pr["head"].get("repo") or {}).get("full_name") == repo:
            if pr["head"]["ref"] == branch:
                print("mine", pr["number"])
            elif pr["title"].startswith("docs(generated)"):
                print("other", pr["number"])
' "$REPO" "$BRANCH" <<< "$open") || die "cannot read the list of pull requests"
mine='' other=''
while read -r kind number; do
    case $kind in mine) mine=$number ;; other) other=$number ;; esac
done <<< "$found"
if [ -n "$other" ]; then
    line warn "main ${main:0:12} drifted: $files files" "pull request #$other renders it; waiting for that one"
    exit 0
fi

# ── what would be sent ───────────────────────────────────────────────────
title="docs(generated): resolve fork-change shas and re-render"
cat > "$run/body" <<EOF
First rendered from main $main by \`scripts/render-drift-pr.sh\`: the entries' \`commit: HEAD\` resolved to the merged commits, then \`FORK_CHANGELOG.md\`, the README table, \`website/public/llms-full.txt\` and the API reference pages with their sidebar rendered again.

Only generated files change. \`scripts/check-docs.sh\` passed on this commit with \`STRICT_RESOLVED=1\`. While this pull request is open, the script updates it when main drifts further; the parent of its commit is the main it was rendered from.
EOF

# ── push, unless the branch already has this content ─────────────────────
# A merged branch that was kept has it too, but nothing more to merge: main may have taken the render back.
if [ -n "$old" ] && ! grep -qxF -- "$old" "$CLONE.pushed" 2> /dev/null; then
    die "$BRANCH holds a commit this script did not make; leaving it alone" "$old"
fi
if [ -n "$old" ] && ! git merge-base --is-ancestor "$old" "$main" && git diff --cached --quiet "$old" -- "${RENDERED[@]}"; then
    say "the branch $BRANCH already has this render"
else
    why="the render could not be committed"
    git -c user.useConfigOnly=true commit --quiet -m "$title"
    new=$(git rev-parse HEAD)
    say "strict check of $new"
    PATH=$tools STRICT_RESOLVED=1 mains bash scripts/check-docs.sh || die "the strict docs check failed; nothing pushed" "$new"
    git show --format=raw "$new" > "$run/commit"
    helper absent "$run/commit" "$run/body" || die "what would be sent did not pass; nothing pushed"
    if [ "$dry" = 1 ]; then
        say "would push $new to $BRANCH (now ${old:-absent})"
    else
        why="the push failed"
        # before the push: a run that is cut right after it must know its own commit again
        printf '%s\n' "$new" >> "$CLONE.pushed"
        # shellcheck disable=SC2016  # git's own shell expands it, in the environment set here
        remote_git -c 'credential.helper=!python3 -I "$RENDER_DRIFT_HELPER" gh auth git-credential' push --quiet \
            --force-with-lease="refs/heads/$BRANCH:$old" "$REMOTE" "$new:refs/heads/$BRANCH"
        say "pushed $new to $BRANCH (was ${old:-absent})"
    fi
fi

if [ -n "$mine" ]; then
    next="pull request #$mine is open"
elif [ "$dry" = 1 ]; then
    next="would open a pull request from $BRANCH"
else
    helper gh api "repos/$REPO/pulls" -X POST -f title="$title" -f head="$BRANCH" -f base=main -F body=@"$run/body" \
        > /dev/null || die "pushed, but could not open the pull request; the next run opens it"
    next="a pull request was opened from $BRANCH"
fi
line warn "main ${main:0:12} drifted: $files files" "$next"
