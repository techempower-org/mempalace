#!/usr/bin/env bash
# check-docs.sh — sanity-check that fork docs are still in sync with reality.
#
# What it checks:
#   1. Test count is DERIVED from `pytest --collect-only -q` and reported;
#      no committed literal is asserted (#473).
#   2. Every fork commit hash referenced in CLAUDE.md / README.md /
#      FORK_CHANGELOG.md actually resolves via `git cat-file -e`.
#   3. FORK_CHANGELOG.md is in sync with docs/fork-changes/ (one file per entry)
#      (re-runs render-docs.py --check internally).
#   4. Every upstream PR mentioned (#NNNN) has a state matching what the
#      doc claims (OPEN / MERGED / CLOSED). Uses `gh pr view`; skipped
#      gracefully if `gh` isn't authenticated.
#   5. website/public/llms-full.txt regenerates clean from its sources.
#   6. website/reference/python-api/ regenerates clean from mempalace/
#      docstrings (re-runs render-api-docs.py --check internally).
#   7. Every "N tools" / "N MCP tools" claim in our docs matches
#      len(mempalace.mcp_server.TOOLS). Competitor counts (README
#      landscape table, ECOSYSTEM.md, llms-full.txt) are excluded.
#   8. Every squash-merged fork PR since the baseline has a docs/fork-changes
#      entry (fork_pr:) or a reasoned line in docs/fork-changes-no-entry.txt
#      (#519). Warn-only unless --strict; delegates to
#      scripts/check-entry-coverage.sh, which is also runnable on its own.
#   9. The failure-shape record set (docs/failure-shapes/*.md) equals the
#      spec's runnable table both ways and every filename matches its own
#      slug — `scripts/failure_shape_recall.py --check-set-only`. Until now
#      this ran only by hand.
#  10. markdownlint over CI's glob set, read from .github/workflows/
#      lint-docs.yml so local and CI cannot drift. Warns (does not pass)
#      when no markdownlint-cli2 runner is installed. A lint that runs only
#      in CI is a check nobody ran (#531: MD052 reached CI on a green tree).
#
# Exit codes:
#   0 — clean
#   1 — at least one drift detected
#   2 — internal error (e.g., not in a git repo)
#
# Usage:
#   scripts/check-docs.sh                  # interactive run
#   scripts/check-docs.sh --quiet          # only print failures
#   scripts/check-docs.sh --strict         # step 8 fails instead of warning
#   STRICT_PR_STATE=1 scripts/check-docs.sh  # warn → error on PR-state drift
#   FORK_DOCS_RENDER_AFTER_MERGE=1 scripts/check-docs.sh
#       pull-request mode (#473): steps 3 and 5 RE-RENDER the outputs in place
#       and pass when rendering succeeds, instead of requiring the committed
#       FORK_CHANGELOG.md / README table / llms-full.txt to match. Those files
#       are refreshed on main after merge by .github/workflows/render-fork-docs.yml,
#       so concurrent PRs no longer conflict on them. Rewrites files: CI only.

set -uo pipefail
shopt -s nullglob

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || {
    echo "✗ not a git repo" >&2
    exit 2
}
cd "$REPO_ROOT"

quiet=0
strict=0
for _arg in "$@"; do
    case "$_arg" in
        --quiet)  quiet=1 ;;
        --strict) strict=1 ;;
    esac
done

step()  { (( quiet )) || printf '\n\033[1m▸ %s\033[0m\n' "$1"; }
ok()    { (( quiet )) || printf '  \033[32m✓\033[0m %s\n' "$1"; }
warn()  { printf '  \033[33m!\033[0m %s\n' "$1" >&2; }
fail()  { printf '  \033[31m✗\033[0m %s\n' "$1" >&2; ((failures++)); }

failures=0

# ── 1. test count ────────────────────────────────────────────────────────
# DERIVED, never asserted against a committed literal (#473). A number in
# README/CLAUDE.md meant every PR that added a test edited the same two lines,
# so a 10-PR wave conflicted there every time and each merge forced the rest to
# re-derive it. The count is reported here for whoever is looking; it is not a
# gate, because there is no longer a literal that can go stale. A literal that
# nothing can contradict is the only kind worth keeping.
step "1/10  test count (derived)"
readme_count=$(grep -oE '[0-9]+ tests pass on `main`' README.md | grep -oE '^[0-9]+' || echo "")
if false; then
    :
else
    # Prefer the repo venv's pytest so the check works without an
    # activated environment. In a git worktree (`.claude/worktrees/...`)
    # `REPO_ROOT` is the worktree dir which has no `.venv`; fall back to
    # the main checkout's `.venv` via `git rev-parse --git-common-dir`
    # so worktree shells get the same behavior as the main checkout.
    # Final fallback is whatever pytest is on PATH; a missing pytest
    # fails hard (#311) rather than silently skipping, because a
    # silent skip lets stale README counts reach CI.
    pytest_bin="$REPO_ROOT/.venv/bin/pytest"
    if [ ! -x "$pytest_bin" ]; then
        common_dir="$(git -C "$REPO_ROOT" rev-parse --git-common-dir 2>/dev/null || true)"
        if [ -n "$common_dir" ]; then
            main_root="$(dirname "$(realpath "$common_dir")")"
            [ -x "$main_root/.venv/bin/pytest" ] && pytest_bin="$main_root/.venv/bin/pytest"
        fi
    fi
    [ -x "$pytest_bin" ] || pytest_bin="$(command -v pytest 2>/dev/null || true)"
    if [ -z "$pytest_bin" ] || [ ! -x "$pytest_bin" ]; then
        fail "no pytest available — install with: uv venv && uv pip install -e '.[dev]'"
    else
        actual_count=$("$pytest_bin" --collect-only -q 2>/dev/null \
            | grep -E "[0-9]+/[0-9]+ tests collected" \
            | head -1 | awk -F'/' '{print $1}' || echo "")
        if [ -z "$actual_count" ]; then
            actual_count=$("$pytest_bin" --collect-only -q 2>/dev/null \
                | grep -E "^[0-9]+ tests collected" \
                | head -1 | awk '{print $1}' || echo "")
        fi
        if [ -z "$actual_count" ]; then
            warn "pytest --collect-only produced no count — skipping"
        elif [ -n "$readme_count" ]; then
            # A literal crept back in. Not a hard failure (it may be a
            # deliberate release note), but say so, because it will go stale
            # and nothing else will notice.
            warn "docs carry a hard-coded test count ($readme_count); suite collects $actual_count — prefer no literal (#473)"
        else
            ok "suite collects $actual_count tests (no committed literal to drift)"
        fi
    fi
fi

# ── 2. commit hash references ────────────────────────────────────────────
step "2/10  commit hashes referenced in docs resolve"
docs=(README.md CLAUDE.md FORK_CHANGELOG.md)
# Strip cross-repo URLs first so we only check hashes that should resolve
# in *this* fork. Pattern: anything inside (https://github.com/<other>/<repo>/commit/HASH)
# where <other>/<repo> is not techempower-org/mempalace.
# For each line, skip the line entirely if it mentions a sibling repo
# (palace-daemon / multipass-structural-memory-eval) or upstream — we
# can't tell which hashes on that line are fork-mempalace vs cross-repo
# without parsing linked URLs by repo, and upstream-sync lines reference
# MemPalace/mempalace commits that only resolve when the upstream remote
# is fetched (never true on CI's shallow origin-only checkout: a squash-
# merged sync severs the ancestry, so e.g. `da5a48c` resolved on the sync
# PR itself but not on any later branch). Treating the whole line as
# cross-repo is the conservative under-call: false negatives (missing a
# real bad hash adjacent to such a mention) but no false positives.
mapfile -t hashes < <(
    for d in "${docs[@]}"; do
        grep -v -E 'palace-daemon|multipass-structural-memory-eval|upstream|/(jphein|techempower-org)/[a-z-]+/commit/' "$d" 2>/dev/null
    done | grep -hoE '`[0-9a-f]{7,40}`' | tr -d '`' | sort -u
)
unresolved=0
for h in "${hashes[@]}"; do
    if ! git cat-file -e "$h" 2>/dev/null; then
        fail "commit hash \`$h\` referenced in docs but does not resolve in this repo"
        ((unresolved++))
    fi
done
if (( unresolved == 0 )) && (( ${#hashes[@]} > 0 )); then
    ok "all ${#hashes[@]} fork hash references resolve"
fi

# ── 2b. every entry's commit is an ANCESTOR of HEAD (#472) ───────────────
# Resolving is not enough. A rebase or a squash merge rewrites the commit,
# the entry keeps the old sha, and `git cat-file -e` still succeeds because
# the object is merely dangling — it stays alive locally and in GitHub's
# unreachable-object store until gc. That is exactly how 13 entries came to
# reference commits unreachable from main while this script reported green.
# Checked per ENTRY (not by scraping markdown) so the failure names the file
# a human has to edit.
# STRICT_RESOLVED=1 additionally rejects the literal `commit: HEAD`. Wired to
# the push-to-main job, because an unresolved entry is only a defect once the
# squash commit exists; on a PR branch HEAD is the correct value. Loud, never
# auto-fixing: resolving is the sweep's job, not a checker's.
strict_resolved=0
case "${STRICT_RESOLVED:-0}" in 1|true|yes|on) strict_resolved=1 ;; esac
for arg in "$@"; do
    [ "$arg" = "--strict-resolved" ] && strict_resolved=1
done
if (( strict_resolved )); then
    step "2b/10 fork-change entry commits are ancestors of HEAD (STRICT: no placeholders)"
else
    step "2b/10 fork-change entry commits are ancestors of HEAD"
fi
py_entries="$REPO_ROOT/.venv/bin/python"
[ -x "$py_entries" ] || py_entries="$(command -v python3 2>/dev/null || true)"
legacy_file="$REPO_ROOT/docs/fork-changes-legacy-shas.txt"
if [ -n "$py_entries" ] && [ -d "$REPO_ROOT/docs/fork-changes" ]; then
    non_ancestors=0
    checked=0
    skipped=0
    while IFS=$'\t' read -r entry_id sha; do
        [ -n "$sha" ] || continue
        # An unresolved placeholder. Only a defect where entries MUST be
        # resolved — a push to main — so it is strict-mode only; a PR branch
        # legitimately carries HEAD until the squash commit exists.
        if [ "$sha" = "HEAD" ]; then
            if (( strict_resolved )); then
                fail "entry '$entry_id' still has \`commit: HEAD\` on main — run scripts/maintain-fork-changes.py (the resolution sweep)"
                ((non_ancestors++))
            fi
            continue
        fi
        # Documented-unrecoverable entries: see the header of that file.
        # Matched on the PAIR (id AND sha). Matching the id alone would
        # exempt the entry forever, so its commit could later be edited to
        # any value — including a plausible wrong sha, which is a real
        # ancestor and passes — without anyone being prompted again.
        if [ -f "$legacy_file" ] \
           && grep -qE "^[[:space:]]*${entry_id}[[:space:]]+${sha}([[:space:]]|#|$)" "$legacy_file"; then
            ((skipped++))
            continue
        fi
        ((checked++))
        if ! git merge-base --is-ancestor "$sha" HEAD 2>/dev/null; then
            if git cat-file -e "$sha" 2>/dev/null; then
                fail "entry '$entry_id' commit \`$sha\` exists but is NOT an ancestor of HEAD (stale branch sha? use commit: HEAD and let the merge resolve it)"
            else
                fail "entry '$entry_id' commit \`$sha\` does not resolve at all"
            fi
            ((non_ancestors++))
        fi
    done < <(
        "$py_entries" "$REPO_ROOT/scripts/fork_changes.py" --commit-refs \
            $( (( strict_resolved )) && printf '%s' --include-head ) 2>/dev/null
    )
    if (( non_ancestors == 0 )); then
        ok "all $checked entry commits are ancestors of HEAD ($skipped documented-legacy skipped)"
    fi
else
    warn "skipping entry-ancestry check (no python or no docs/fork-changes/)"
fi

# ── 2c. no fork-change seq is shared outside the baseline ────────────────
# Concurrent pull requests each take --next-seq, so two entries sharing a seq is expected and never blocks a merge
# (#473): on a pull request this only warns. After the merge maintain-fork-changes gives the later entry the next
# free seq, so on main a shared seq that survives is refused. The groups already shared when this check arrived are
# listed in docs/fork-changes-legacy-seqs.txt and pass only while exactly as listed.
step "2c/10 no fork-change seq is shared outside the baseline"
if [ -n "$py_entries" ] && [ -d "$REPO_ROOT/docs/fork-changes" ]; then
    seq_rc=0
    seq_out=$("$py_entries" "$REPO_ROOT/scripts/fork_changes.py" --check-seq \
        --dir "$REPO_ROOT/docs/fork-changes" --seq-baseline "$REPO_ROOT/docs/fork-changes-legacy-seqs.txt" 2>&1) \
        || seq_rc=$?
    if (( seq_rc == 0 )); then
        ok "no fork-change seq is shared outside the baseline"
    elif (( seq_rc == 1 )); then
        while IFS= read -r line; do
            [ -n "$line" ] || continue
            if [ "${FORK_DOCS_RENDER_AFTER_MERGE:-0}" = 1 ]; then
                warn "$line"
            else
                fail "$line"
            fi
        done <<< "$seq_out"
    else
        fail "the seq check could not run: $seq_out"
    fi
else
    warn "skipping the shared-seq check (no python or no docs/fork-changes/)"
fi

# ── 3. FORK_CHANGELOG.md is up-to-date with the canonical entries ────────
step "3/10  FORK_CHANGELOG.md regenerates clean"
render_bin="$REPO_ROOT/scripts/render-docs.py"
if [ -x "$render_bin" ]; then
    py="$REPO_ROOT/.venv/bin/python"
    [ -x "$py" ] || py="$(command -v python3 2>/dev/null || true)"
    if [ -z "$py" ]; then
        warn "no python interpreter — skipping render check"
    elif [ "${FORK_DOCS_RENDER_AFTER_MERGE:-0}" = 1 ]; then
        if "$py" "$render_bin" >/dev/null; then
            ok "docs/fork-changes/ renders (outputs are refreshed on main after merge)"
        else
            fail "scripts/render-docs.py failed to render docs/fork-changes/"
        fi
    elif "$py" "$render_bin" --check >/dev/null 2>&1; then
        ok "FORK_CHANGELOG.md matches docs/fork-changes/"
    else
        fail "FORK_CHANGELOG.md is stale — run scripts/render-docs.py to regenerate"
    fi
else
    warn "scripts/render-docs.py not present — skipping render check"
fi

# ── 4. upstream PR states ────────────────────────────────────────────────
step "4/10  upstream PR states match doc claims"
if ! command -v gh >/dev/null 2>&1; then
    warn "gh not on PATH — skipping PR state check"
elif ! gh auth status >/dev/null 2>&1; then
    warn "gh not authenticated — skipping PR state check"
else
    # Pull every #NNNN reference from the docs, dedupe.
    mapfile -t pr_numbers < <(grep -hoE '#[0-9]{2,5}' "${docs[@]}" 2>/dev/null \
        | grep -oE '[0-9]+' | sort -u)
    drift=0
    for n in "${pr_numbers[@]}"; do
        # Heuristic: only check PRs (not issues). gh handles either; on
        # state==null we assume it's an issue and skip.
        state=$(gh pr view "$n" --repo MemPalace/mempalace --json state \
            --jq '.state' 2>/dev/null || echo "")
        [ -z "$state" ] && continue
        # Pull all doc lines mentioning this PR for context comparison.
        # We don't try to parse exhaustively; just flag when a doc says
        # MERGED but gh says OPEN, or vice versa.
        doc_says_merged=0; doc_says_open=0; doc_says_closed=0
        for d in "${docs[@]}"; do
            # EVERY line mentioning this PR, not just the first (#516). With
            # `head -1` the check answered "does the FIRST mention agree?"
            # rather than "do all mentions agree?", so a drifted claim after a
            # correct one was invisible — and, in the other direction, a
            # narrative whose first line said "was open" was reported as drift
            # even though a later line said "merged".
            #
            # The boundary matters as much as the iteration: the old claim scan
            # used `(#$n|/$n)` with no right boundary, so `#101` matched
            # `#1018`/`#1021`/`#1023`, while the commentary scan below it used
            # `[^0-9]` — the two loops could read different lines and reach a
            # conclusion neither line supported. One scan, one regex, anchored
            # on either a non-digit or end of line.
            while IFS= read -r line; do
                [ -z "$line" ] && continue
                # A line naming several PRs cannot be attributed to any one of
                # them: "superseded by #1377, which closed #1286" says nothing
                # about #1377's own state. Skipped per LINE now, rather than
                # zeroing the whole document's claims.
                other_prs=$(printf '%s' "$line" | grep -oE '#[0-9]{2,5}' \
                    | grep -vc "^#$n$" || true)
                (( other_prs > 0 )) && continue
                # A state WORD is not a state CLAIM. "opencode",
                # "openai-compat" and "reopened" merely contain "open"; so do
                # the phrases "open-and-refuse sequence" and "open the
                # drawers", which assert nothing about any PR. Requiring a
                # claim shape — a parenthesised marker like "(OPEN)", or a
                # copula such as "is/was/stays/remains/now [still] open" —
                # keeps every real claim in this repo while dropping all of
                # those. Measured against all 13 cases found here.
                #
                # This is the same defect as the one above seen from the other
                # end: `head -1` decided WHICH lines are read, this decides
                # WHAT counts as a claim on a line. Fixing only the first
                # trades a false negative for false positives across exactly
                # the documents that describe PR states.
                low=$(printf '%s' "$line" | tr A-Z a-z)
                for st in merged open closed; do
                    printf '%s' "$low" | grep -qE \
                        "(\($st\b|\b(is|was|are|were|still|stays|stayed|remains|remained|now)[[:space:]]+(still[[:space:]]+)?$st\b)" \
                        || continue
                    case "$st" in
                        merged) doc_says_merged=1 ;;
                        open)   doc_says_open=1 ;;
                        closed) doc_says_closed=1 ;;
                    esac
                done
            done < <(grep -E "(#$n([^0-9]|\$)|/pull/$n([^0-9]|\$))" "$d" 2>/dev/null || true)
        done
        # If both states appear, it's commentary too.
        if (( doc_says_merged )) && (( doc_says_open )); then
            continue
        fi
        case "$state" in
            MERGED)
                if (( doc_says_open )) && (( ! doc_says_merged )); then
                    if [ "${STRICT_PR_STATE:-0}" = "1" ]; then
                        fail "PR #$n is MERGED upstream, docs still say OPEN"
                    else
                        warn "PR #$n is MERGED upstream, docs still say OPEN"
                    fi
                    ((drift++))
                fi
                ;;
            OPEN)
                if (( doc_says_merged )) && (( ! doc_says_open )); then
                    if [ "${STRICT_PR_STATE:-0}" = "1" ]; then
                        fail "PR #$n is OPEN upstream, docs say MERGED"
                    else
                        warn "PR #$n is OPEN upstream, docs say MERGED"
                    fi
                    ((drift++))
                fi
                ;;
            CLOSED)
                if (( doc_says_open )) && (( ! doc_says_closed )); then
                    if [ "${STRICT_PR_STATE:-0}" = "1" ]; then
                        fail "PR #$n is CLOSED (not merged), docs say OPEN"
                    else
                        warn "PR #$n is CLOSED (not merged), docs say OPEN"
                    fi
                    ((drift++))
                fi
                ;;
        esac
    done
    if (( drift == 0 )) && (( ${#pr_numbers[@]} > 0 )); then
        ok "all ${#pr_numbers[@]} PR references match upstream state"
    fi
fi

# ── 5. llms-full.txt regenerates clean from its sources ─────────────────
step "5/10  llms-full.txt regenerates clean"
llms_bin="$REPO_ROOT/scripts/render-llms-full.py"
if [ -x "$llms_bin" ]; then
    py="$REPO_ROOT/.venv/bin/python"
    [ -x "$py" ] || py="$(command -v python3 2>/dev/null || true)"
    if [ -z "$py" ]; then
        warn "no python interpreter — skipping llms-full check"
    elif [ "${FORK_DOCS_RENDER_AFTER_MERGE:-0}" = 1 ]; then
        if "$py" "$llms_bin" >/dev/null; then
            ok "llms-full.txt renders (refreshed on main after merge)"
        else
            fail "scripts/render-llms-full.py failed to render"
        fi
    elif "$py" "$llms_bin" --check >/dev/null; then
        ok "website/public/llms-full.txt matches its sources"
    else
        fail "website/public/llms-full.txt is stale — run scripts/render-llms-full.py"
    fi
else
    warn "scripts/render-llms-full.py not present — skipping llms-full check"
fi

# ── 6. Python API reference regenerates clean from source docstrings ────
step "6/10  python-api/ regenerates clean"
api_bin="$REPO_ROOT/scripts/render-api-docs.py"
if [ -x "$api_bin" ]; then
    py="$REPO_ROOT/.venv/bin/python"
    [ -x "$py" ] || py="$(command -v python3 2>/dev/null || true)"
    if [ -z "$py" ]; then
        warn "no python interpreter — skipping api-docs check"
    elif "$py" "$api_bin" --check >/dev/null 2>&1; then
        ok "website/reference/python-api/ matches mempalace/ docstrings"
    else
        fail "website/reference/python-api/ is stale — run scripts/render-api-docs.py"
    fi
else
    warn "scripts/render-api-docs.py not present — skipping api-docs check"
fi

# ── 7. MCP tool count claims match mcp_server.TOOLS ─────────────────────
step "7/10  MCP tool count in docs matches mcp_server.TOOLS"
py="$REPO_ROOT/.venv/bin/python"
[ -x "$py" ] || py="$(command -v python3 2>/dev/null || true)"
if [ -z "$py" ]; then
    warn "no python interpreter — skipping tool-count check"
else
    # Count via AST (import-free, stdlib only — mirrors render-api-docs.py,
    # avoids importing the runtime stack just to count a dict literal).
    expected=$("$py" - <<'PYEOF' 2>/dev/null || echo ""
import ast, sys
tree = ast.parse(open("mempalace/mcp_server.py", encoding="utf-8").read())
for n in ast.walk(tree):
    if (isinstance(n, ast.Assign)
            and any(getattr(t, "id", None) == "TOOLS" for t in n.targets)
            and isinstance(n.value, ast.Dict)):
        print(len(n.value.keys)); sys.exit(0)
sys.exit(1)
PYEOF
)
    if [ -z "$expected" ]; then
        warn "could not parse TOOLS from mempalace/mcp_server.py — skipping tool-count check"
    else
        # Competitor tool counts live in the landscape comparison table
        # (README.md), the ecosystem notes (docs/ECOSYSTEM.md), and
        # website/public/llms-full.txt (which embeds the README verbatim).
        # Those are other projects' surfaces, not ours, so exclude them.
        # Every remaining "N tools" / "N MCP tools" mention in tracked docs
        # must equal len(TOOLS). The total count is always the integer
        # immediately before "tools" (even in "5 of 34 tools", the 34 is
        # the total), so a single regex captures the right number.
        tc_drift=0
        while IFS= read -r line; do
            # A single line can hold more than one "N tools" match, so check
            # every number on it, not just the first.
            for n in $(printf '%s\n' "$line" | grep -oE '[0-9]+ (MCP )?tools' | grep -oE '^[0-9]+'); do
                if [ "$n" != "$expected" ]; then
                    fail "tool-count drift: ${line%%:*} claims '$n tools' (expected $expected)"
                    tc_drift=1
                fi
            done
        done < <(git grep -nE '[0-9]+ (MCP )?tools' -- '*.md' '*.json' \
                   ':!README.md' ':!docs/ECOSYSTEM.md' ':!website/public/llms-full.txt' \
                   ':!FORK_CHANGELOG.md' ':!docs/specs/*' 2>/dev/null)
        # FORK_CHANGELOG.md is a historical record rendered from
        # docs/fork-changes/ — entries legitimately state the tool count
        # AS OF their date (e.g. "stays at 39 tools" from the v3.5 sync), so
        # it is excluded rather than rewritten every time the surface grows.
        # docs/specs/ are dated design documents with the same property:
        # they describe the surface as measured when the spec was written.
        (( tc_drift == 0 )) && ok "all doc tool-count claims == $expected"
    fi
fi

# Check 6 (fork-only YAML commits → CLAUDE.md row inventory) retired
# 2026-05-11: the CLAUDE.md row inventory it validated was removed in
# favor of a pointer block to FORK_CHANGELOG.md + techempower-org/mempalace
# issues. Check 3 (FORK_CHANGELOG.md ↔ YAML) already guarantees the
# meaningful sync property — every fork-only YAML commit appears in the
# rendered FORK_CHANGELOG.md by construction, so a separate CLAUDE.md
# check would be redundant.

# ── 8. every merged fork PR documented ───────────────────────────────────
# check-docs verified render parity, sha resolution, sha ancestry and upstream
# PR states — but never that a merged fork PR documented itself, so #517 was
# green with no entry at all (#519). Delegated to a standalone script so it can
# run on its own (a pre-push hook, the sweep) and so its tests can drive the
# REAL script over throwaway repos.
step "8/10  every merged fork PR has a fork-changes entry"
_cov_args=()
(( quiet ))  && _cov_args+=(--quiet)
(( strict )) && _cov_args+=(--strict)
if [ -x "$REPO_ROOT/scripts/check-entry-coverage.sh" ]; then
    if ! "$REPO_ROOT/scripts/check-entry-coverage.sh" "${_cov_args[@]+"${_cov_args[@]}"}"; then
        fail "merged fork PRs are missing docs/fork-changes entries (see above)"
    fi
else
    warn "scripts/check-entry-coverage.sh not found — step skipped"
fi


# ── 9. failure-shape record set ───────────────────────────────────────────
# The set check passed at every step of #531 — by hand. That stops being true
# the first time someone edits the spec's runnable table without touching the
# files, or renames a file without its slug. Delegated to the harness's own
# --check-set-only so there is one definition of "the set".
step "9/10  failure-shape record set matches the spec"
py="$REPO_ROOT/.venv/bin/python"
[ -x "$py" ] || py="$(command -v python3 2>/dev/null || true)"
recall_bin="$REPO_ROOT/scripts/failure_shape_recall.py"
if [ ! -f "$recall_bin" ]; then
    warn "scripts/failure_shape_recall.py not found — record-set check skipped"
elif [ -z "$py" ]; then
    warn "no python interpreter — record-set check skipped"
else
    set_out="$("$py" "$recall_bin" --check-set-only 2>&1)"
    set_rc=$?
    if (( set_rc == 0 )); then
        ok "failure-shape record set matches the spec (--check-set-only)"
    else
        printf '%s\n' "$set_out" | sed 's/^/    /' >&2
        fail "failure-shape record set drifted from the spec (see above)"
    fi
fi

# ── 10. markdownlint, CI's glob set ───────────────────────────────────────
# lint-docs.yml is the only place CI's globs are written; read them from there
# rather than keeping a second list that can drift. The runner is node-based
# and check-docs.yml installs no node, so "not installed" is a warning that
# names the install line — never a silent pass.
step "10/10 markdownlint over CI's glob set (lint-docs.yml)"
lint_wf="$REPO_ROOT/.github/workflows/lint-docs.yml"
ml_globs=()
if [ -f "$lint_wf" ]; then
    while IFS= read -r g; do
        [ -n "$g" ] && ml_globs+=("$g")
    done < <(awk '/^[[:space:]]*globs:[[:space:]]*\|/{f=1; next}
                  f && /^[[:space:]]+[^[:space:]]/{sub(/^[[:space:]]+/, ""); print; next}
                  f {exit}' "$lint_wf")
fi
if (( ${#ml_globs[@]} == 0 )); then
    warn "could not read globs from .github/workflows/lint-docs.yml — falling back to docs/**/*.md"
    ml_globs=('docs/**/*.md')
else
    ok "${#ml_globs[@]} globs from .github/workflows/lint-docs.yml"
fi
ml_bin="$(command -v markdownlint-cli2 2>/dev/null || true)"
if [ -z "$ml_bin" ] && [ -x "$HOME/.npm-global/bin/markdownlint-cli2" ]; then
    ml_bin="$HOME/.npm-global/bin/markdownlint-cli2"
fi
if [ -z "$ml_bin" ]; then
    warn "markdownlint-cli2 not found — lint step skipped locally; CI's lint-docs.yml still runs it (npm i -g markdownlint-cli2)"
else
    ml_out="$("$ml_bin" "${ml_globs[@]}" 2>&1)"
    ml_rc=$?
    if (( ml_rc == 0 )); then
        ok "markdownlint clean: $(printf '%s\n' "$ml_out" | grep -oE 'Linting: [0-9]+ files' || echo 'ok')"
    else
        printf '%s\n' "$ml_out" | grep -vE '^(markdownlint-cli2 v|Finding:)' | sed 's/^/    /' >&2
        fail "markdownlint reported issues (see above) — the same set CI's lint-docs.yml runs"
    fi
fi

# ── summary ──────────────────────────────────────────────────────────────
if (( failures == 0 )); then
    (( quiet )) || printf '\n\033[1;32m✦ docs clean\033[0m\n'
    exit 0
else
    printf '\n\033[1;31m✗ %d issue(s) found\033[0m\n' "$failures" >&2
    exit 1
fi
