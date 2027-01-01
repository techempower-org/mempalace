#!/usr/bin/env bash
# render-drift-pr.sh: open or update ONE docs(generated) pull request when main's rendered docs are behind.
#
# A pull request carries only its entry in docs/fork-changes/, with `commit: HEAD`. After the merge the sha has to be
# resolved and FORK_CHANGELOG.md, the README table and llms-full.txt rendered again. .github/workflows/
# render-fork-docs.yml does that on main; this does it without Actions, from a timer, and through a pull request.
#
#   scripts/render-drift-pr.sh [--dry-run]
#
# It works in a clone of its own, which it resets hard on every run: it refuses any other checkout. It fetches first
# and uses main's literal sha, because against a stale origin/main every newer entry reads as "not an ancestor".
# All branches are fetched: the docs name commits that only other branches hold.
#
# It pushes only what the strict scripts/check-docs.sh passes, only the rendered files, and only with a lease on the
# branch head it saw. It pushes nothing when the open branch already has the same content, so a main that moved for
# other reasons does not void a review. It never merges and never writes main.
#
# Exit: 0 nothing to do, or the pull request is open and current; 1 something is wrong, nothing half-done is left that
# the next run does not finish; 2 usage.
#
# Settings (environment): RENDER_DRIFT_CLONE, the clone (~/.cache/mempalace-render-drift/repo); RENDER_DRIFT_BIN, a
# directory with a python that has the dev extra (default: a venv beside the clone, made with uv and refreshed when
# pyproject.toml changes); RENDER_DRIFT_REPO and RENDER_DRIFT_REMOTE. GitHub is reached with the login of `gh`.
set -euo pipefail

BRANCH=docs/generated-refresh
RENDERED=(docs/fork-changes FORK_CHANGELOG.md README.md website/public/llms-full.txt)
REPO=${RENDER_DRIFT_REPO:-techempower-org/mempalace}
REMOTE=${RENDER_DRIFT_REMOTE:-https://github.com/$REPO.git}
CLONE=${RENDER_DRIFT_CLONE:-$HOME/.cache/mempalace-render-drift/repo}

dry=0
case "${1-}" in
    "") ;;
    --dry-run) dry=1 ;;
    *) echo "usage: render-drift-pr.sh [--dry-run]" >&2; exit 2 ;;
esac
[ $# -le 1 ] || { echo "usage: render-drift-pr.sh [--dry-run]" >&2; exit 2; }

say() { echo "render-drift: $*"; }
die() { echo "render-drift: $*" >&2; exit 1; }

mkdir -p "$(dirname "$CLONE")"
exec 9> "$CLONE.lock"
flock -n 9 || { say "another run holds $CLONE.lock; nothing done"; exit 0; }

# ── the clone, at the real main ──────────────────────────────────────────
if [ ! -e "$CLONE" ]; then
    git init -q "$CLONE"
    git -C "$CLONE" remote add origin "$REMOTE"
    touch "$CLONE/.git/render-drift-clone"
fi
[ -f "$CLONE/.git/render-drift-clone" ] || die "$CLONE is not a clone this script made; it would be reset hard"
cd "$CLONE"
# gh's login for github.com, whatever helper the account has
auth=(-c credential.helper= -c 'credential.helper=!gh auth git-credential')
git "${auth[@]}" fetch --quiet --prune --no-tags origin '+refs/heads/*:refs/remotes/origin/*'
main=$(git rev-parse --verify 'refs/remotes/origin/main^{commit}')
old=$(git rev-parse --quiet --verify "refs/remotes/origin/$BRANCH^{commit}" || true)
git checkout --quiet --force --detach "$main"
git clean -ffdq

# ── a python that can render and check ───────────────────────────────────
if [ -n "${RENDER_DRIFT_BIN:-}" ]; then
    bin=$RENDER_DRIFT_BIN
else
    venv=$CLONE.venv bin=$CLONE.venv/bin
    want=$(sha256sum < pyproject.toml)
    if [ "$(cat "$venv/render-drift-stamp" 2>/dev/null || true)" != "$want" ]; then
        say "installing the dev extra into $venv"
        uv venv --quiet --clear "$venv"
        uv pip install --quiet --python "$bin/python" -e ".[dev]"
        printf '%s\n' "$want" > "$venv/render-drift-stamp"
    fi
fi
export PATH="$bin:$PATH" PYTHONPATH="$CLONE" PYTHONDONTWRITEBYTECODE=1

# ── resolve and render ───────────────────────────────────────────────────
for step in maintain-fork-changes render-docs render-llms-full; do
    python "scripts/$step.py" || die "scripts/$step.py failed at $main"
done
if [ -z "$(git status --porcelain)" ]; then
    say "main $main is rendered; nothing to do"
    exit 0
fi
git add -- "${RENDERED[@]}"
stray=$(git status --porcelain | grep -v '^[AMDR]  ' || true)
[ -z "$stray" ] || die "the render touched files it should not: $stray"

# ── is a pull request open? ──────────────────────────────────────────────
# Only branches of this repository count: anyone can open one from a fork with the same title and branch name.
open=$(gh api --paginate "repos/$REPO/pulls?state=open&base=main&per_page=100") || die "cannot list the pull requests"
found=$(python -c '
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
    say "main $main has drifted, but pull request #$other already renders it; waiting for that one"
    exit 0
fi

# ── push, unless the branch already has this content ─────────────────────
if [ -n "$old" ] && git diff --cached --quiet "$old" -- "${RENDERED[@]}"; then
    say "the branch $BRANCH already has this render"
else
    if [ -n "$old" ]; then
        case $(git log -1 --format=%s "$old") in
            "docs(generated): "*) ;;
            *) die "$BRANCH holds a commit this script did not make ($old); not overwriting it" ;;
        esac
    fi
    # never an identity made up from the host name: the commit is public
    git -c user.useConfigOnly=true commit --quiet -m "docs(generated): resolve fork-change shas and re-render"
    new=$(git rev-parse HEAD)
    say "strict check of $new"
    STRICT_RESOLVED=1 bash scripts/check-docs.sh || die "the strict docs check failed at $new; nothing pushed"
    if [ "$dry" = 1 ]; then
        say "would push $new to $BRANCH (now ${old:-absent})"
    else
        git "${auth[@]}" push --quiet --force-with-lease="refs/heads/$BRANCH:$old" origin "$new:refs/heads/$BRANCH"
        say "pushed $new to $BRANCH (was ${old:-absent})"
    fi
fi

if [ -n "$mine" ]; then
    say "pull request #$mine is open"
elif [ "$dry" = 1 ]; then
    say "would open a pull request from $BRANCH"
else
    body=$(mktemp)
    trap 'rm -f "$body"' EXIT
    cat > "$body" <<EOF
First rendered from main $main by \`scripts/render-drift-pr.sh\`: the entries' \`commit: HEAD\` resolved to the merged commits, then \`FORK_CHANGELOG.md\`, the README table and \`website/public/llms-full.txt\` rendered again.

Only generated files change. \`scripts/check-docs.sh\` passed on this commit with \`STRICT_RESOLVED=1\`. While this pull request is open, the script updates it when main drifts further; the parent of its commit is the main it was rendered from.
EOF
    gh api "repos/$REPO/pulls" -X POST -f title="docs(generated): resolve fork-change shas and re-render" \
        -f head="$BRANCH" -f base=main -F body=@"$body" > /dev/null || die "pushed, but could not open the pull request; the next run opens it"
    say "opened the pull request from $BRANCH"
fi
