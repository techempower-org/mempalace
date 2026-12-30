#!/usr/bin/env bash
# sweep-fork-changes.sh — the resolution sweep, the lead's last step of every
# merge wave (docs/fork-changes/README.md, docs/fork-changes/SWEEP.md).
#
# Resolves every landed `commit: HEAD` entry against origin/main, re-renders
# the outputs, and commits the result on the current (sweep) branch. Every
# precondition is asserted BEFORE anything is committed, and the
# preconditions about the base run before anything is written at all:
#
#   1. the tree is clean and the branch is not main (the commit must hold the
#      sweep and nothing else, and never land on main directly);
#   2. base == origin/main: the branch contains origin/main's tip;
#   3. the base carries the file-add resolver and `--include-head`. Without
#      `--include-head` the "zero placeholders remain" check is blind: the
#      enumeration skips HEAD entries, so it reports zero however many remain;
#   4. the branch adds NO entry file. An entry of its own would read
#      `commit: HEAD`, and the sweep's own --strict-resolved gate could then
#      never pass (README: "The sweep branch adds no entry of its own");
#   5. resolve against origin/main, never a branch;
#   6. zero `commit: HEAD` remain, and every written sha is an ancestor;
#   7. the renderers are idempotent (a second run changes nothing);
#   8. check-docs.sh exits 0 plain AND with --strict-resolved;
#   9. ruff check, then the full test suite.
#
# Usage:
#   scripts/sweep-fork-changes.sh             # run every check, then commit
#   scripts/sweep-fork-changes.sh --dry-run   # run every check, leave the
#                                             # result uncommitted in the tree
#
# Exit: 0 swept (or nothing to sweep), 1 a check failed, 2 internal/usage.
# Part of #476; moved out of scratch in #496.

set -uo pipefail

dry_run=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) dry_run=1 ;;
        -h|--help) sed -n '2,/^set -uo/{/^#/p}' "$0"; exit 0 ;;
        *) echo "unknown argument: $arg" >&2; exit 2 ;;
    esac
done

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || {
    echo "✗ not a git repo" >&2
    exit 2
}
cd "$REPO_ROOT" || exit 2

step() { printf '\n\033[1m▸ %s\033[0m\n' "$1"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; }
fail() { printf '  \033[31m✗\033[0m %s\n' "$1" >&2; exit 1; }

BASE=origin/main
ENTRIES=docs/fork-changes

# Same interpreter fallback as check-docs.sh / ship-prep.sh: this tree's venv,
# then the main checkout's (a worktree usually has none), then python3.
venv_bin() {
    local name="$1" common_dir main_root
    if [ -x "$REPO_ROOT/.venv/bin/$name" ]; then
        printf '%s' "$REPO_ROOT/.venv/bin/$name"; return
    fi
    common_dir="$(git rev-parse --git-common-dir 2>/dev/null || true)"
    if [ -n "$common_dir" ]; then
        main_root="$(dirname "$(realpath "$common_dir")")"
        if [ -x "$main_root/.venv/bin/$name" ]; then
            printf '%s' "$main_root/.venv/bin/$name"; return
        fi
    fi
    command -v "$name" 2>/dev/null || true
}
py="$(venv_bin python)"
[ -n "$py" ] || py="$(command -v python3 2>/dev/null || true)"
[ -n "$py" ] || { echo "✗ no python interpreter" >&2; exit 2; }

# ── 1. a clean tree on a branch that is not main ────────────────────────
step "1/9  clean tree on a sweep branch"
[ -z "$(git status --porcelain)" ] || fail "the working tree is not clean; the sweep commit must hold the sweep and nothing else"
branch="$(git symbolic-ref --short -q HEAD || true)"
[ -n "$branch" ] || fail "HEAD is detached; create a sweep branch from $BASE first"
[ "$branch" != main ] || fail "on main; the sweep goes in its own pull request (git switch -c docs/fork-changes-sweep-<date> $BASE)"
ok "on '$branch', tree clean"

# ── 2. base == origin/main ──────────────────────────────────────────────
step "2/9  branch starts from $BASE"
git fetch -q origin main || fail "git fetch origin main failed"
base_sha="$(git rev-parse -q --verify "$BASE^{commit}")" || fail "$BASE does not resolve"
[ "$(git merge-base HEAD "$BASE")" = "$base_sha" ] \
    || fail "the branch does not contain $BASE's tip ($base_sha); rebuild it from $BASE so entries merged since are resolved too"
ok "base is $BASE (${base_sha:0:7})"

# ── 3. the base carries the file-add resolver and --include-head ────────
# Checked on the base's own blobs, not the working tree. Without
# --include-head, `fork_changes.py --commit-refs` drops HEAD entries before
# anything looks at them, so step 6 below and check-docs' strict mode would
# both count zero placeholders whatever the truth: a blind instrument.
step "3/9  the base carries the file-add resolver and --include-head"
git show "$BASE:scripts/fork_changes.py" 2>/dev/null | grep -q -- '--include-head' \
    || fail "$BASE's scripts/fork_changes.py has no --include-head; the 'zero commit: HEAD remain' check would be blind. Sweep from a base that has it."
git show "$BASE:scripts/check-docs.sh" 2>/dev/null | grep -q -- '--include-head' \
    || fail "$BASE's scripts/check-docs.sh does not pass --include-head; its --strict-resolved check would be blind. Sweep from a base that has it."
git show "$BASE:scripts/maintain-fork-changes.py" 2>/dev/null | grep -q 'def resolve_head_by_file_add' \
    || fail "$BASE's scripts/maintain-fork-changes.py has no file-add resolver; sweep from a base that has it."
ok "file-add resolver and --include-head present on $BASE"

# ── 4. the branch adds no entry of its own ──────────────────────────────
step "4/9  the branch adds no entry file"
own_entries="$(git diff --name-only --diff-filter=A "$BASE"...HEAD -- "$ENTRIES/" | grep -E '\.ya?ml$' || true)"
[ -z "$own_entries" ] \
    || fail "the sweep branch adds an entry ($own_entries); it would read commit: HEAD and the sweep's own --strict-resolved gate could never pass"
ok "no entry added"

# ── 5. resolve against origin/main ──────────────────────────────────────
step "5/9  resolve landed commit: HEAD entries against $BASE"
"$py" scripts/maintain-fork-changes.py --branch="$BASE" \
    || fail "maintain-fork-changes.py reported unresolved entries (see above)"
resolved="$(git diff --name-only -- "$ENTRIES/" | grep -cE '\.ya?ml$' || true)"
ok "$resolved entry file(s) resolved"

# ── 6. zero placeholders remain; every written sha is an ancestor ───────
step "6/9  zero commit: HEAD remain; every written sha is an ancestor of $BASE"
refs="$("$py" scripts/fork_changes.py --commit-refs --include-head)" \
    || fail "fork_changes.py --commit-refs failed"
remaining="$(printf '%s\n' "$refs" | awk -F'\t' '$2 == "HEAD" { print $1 }')"
[ -z "$remaining" ] || fail "still commit: HEAD: $(printf '%s' "$remaining" | tr '\n' ' ')"
while IFS= read -r f; do
    [ -n "$f" ] || continue
    sha="$(sed -nE 's/^commit:[[:space:]]*["'\'']?([0-9a-fA-F]+)["'\'']?[[:space:]]*$/\1/p' "$f" | head -n 1)"
    [ -n "$sha" ] || fail "$f: no sha written to commit:"
    git merge-base --is-ancestor "$sha" "$BASE" 2>/dev/null \
        || fail "$f: commit $sha is not an ancestor of $BASE"
done < <(git diff --name-only -- "$ENTRIES/" | grep -E '\.ya?ml$' || true)
ok "no placeholders; $resolved written sha(s) are ancestors of $BASE"

# ── 7. renderers, run twice: the second run must change nothing ─────────
step "7/9  renderers (and idempotent)"
render() {
    "$py" scripts/render-docs.py >/dev/null \
        && "$py" scripts/render-llms-full.py >/dev/null \
        && "$py" scripts/render-api-docs.py >/dev/null
}
snapshot() { { git status --porcelain; git diff --binary; } | sha256sum; }
render || fail "a renderer failed"
first="$(snapshot)"
render || fail "a renderer failed on the second run"
[ "$(snapshot)" = "$first" ] || fail "the renderers are not idempotent: a second run changed the tree"
untracked="$(git ls-files --others --exclude-standard)"
[ -z "$untracked" ] || fail "the sweep created untracked files: $untracked"
own_entries="$(git diff --name-only --diff-filter=A HEAD -- "$ENTRIES/" || true)"
[ -z "$own_entries" ] || fail "an entry file was added during the sweep: $own_entries"
ok "rendered; a second run changes nothing"

# ── 8. check-docs, permissive and strict ────────────────────────────────
step "8/9  check-docs.sh, plain and --strict-resolved"
bash scripts/check-docs.sh --quiet || fail "check-docs.sh (plain) failed"
bash scripts/check-docs.sh --quiet --strict-resolved || fail "check-docs.sh --strict-resolved failed"
ok "check-docs.sh exits 0 both ways"

# ── 9. ruff, then the full suite ────────────────────────────────────────
step "9/9  ruff check and the full suite"
ruff_bin="$(venv_bin ruff)"
[ -n "$ruff_bin" ] || fail "no ruff found (uv pip install -e '.[dev]')"
"$ruff_bin" check . || fail "ruff check failed"
"$py" -m pytest tests/ -x -q || fail "the test suite failed"
ok "ruff clean, suite green"

# ── commit ──────────────────────────────────────────────────────────────
if [ -z "$(git status --porcelain)" ]; then
    printf '\n\033[1;32m✦ nothing to sweep: no landed commit: HEAD, renders current\033[0m\n'
    exit 0
fi
if (( dry_run )); then
    printf '\n\033[1;32m✦ dry run: %s entry file(s) resolved, every check green; left uncommitted\033[0m\n' "$resolved"
    git status --short
    exit 0
fi
git diff --name-only -z | xargs -0 git add --
git commit -q -m "docs(fork-changes): resolution sweep, $resolved landed commit: HEAD resolved" \
    -m "Resolved against $BASE (${base_sha:0:7}) by scripts/sweep-fork-changes.sh; the branch adds no entry of its own." \
    || fail "git commit failed"
printf '\n\033[1;32m✦ swept: %s entry file(s) resolved, committed %s on %s\033[0m\n' \
    "$resolved" "$(git rev-parse --short HEAD)" "$branch"
echo "  next: push the branch and open the sweep pull request."
