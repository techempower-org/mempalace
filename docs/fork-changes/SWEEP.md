# The resolution sweep — runbook

The sweep resolves every landed `commit: HEAD` entry to its squash sha and
refreshes the rendered outputs. It is the lead's **last step of every merge
wave**, as one dedicated pull request. Why it is not a lane's job, and why it
resolves against `origin/main`, is in [README.md](README.md#the-resolution-sweep-is-the-leads-last-step-of-every-wave).

`scripts/sweep-fork-changes.sh` encodes the whole procedure. It asserts every
precondition before it commits, and the ones about the base before it writes
anything.

## Run it

After the wave's last merge:

    git fetch origin main
    git switch -c docs/fork-changes-sweep-<date> origin/main
    scripts/sweep-fork-changes.sh --dry-run   # every check, nothing committed
    git restore .                             # discard the dry run's result
    scripts/sweep-fork-changes.sh             # every check, then one commit

Then push the branch and open the pull request. Name the resolved entries
in its body; the script prints them.

## What it checks, in order

1. The tree is clean and the branch is not `main`.
2. The branch contains `origin/main`'s tip (it fetches first).
3. `origin/main` carries the file-add resolver
   (`resolve_head_by_file_add` in `scripts/maintain-fork-changes.py`) and
   `--include-head` in both `scripts/fork_changes.py` and
   `scripts/check-docs.sh`. These are read from `origin/main`'s own files,
   not the working tree. Without `--include-head` the enumeration drops
   every `HEAD` entry before anything looks at it, so "zero placeholders
   remain" would read zero however many remain.
4. The branch adds no entry file (below).
5. `scripts/maintain-fork-changes.py --branch=origin/main` resolves, and
   reports nothing unresolved.
6. No entry still reads `commit: HEAD`, and every sha it wrote is an
   ancestor of `origin/main`.
7. The three renderers run, and a second run changes nothing.
8. `scripts/check-docs.sh` exits 0 plain and with `--strict-resolved`.
9. `ruff check .` and the full test suite pass.

Exit codes: 0 swept (or nothing to sweep), 1 a check failed, 2 internal or
usage error.

## The sweep must not add its own entry

Every other pull request adds one file under `docs/fork-changes/`. The sweep
pull request adds **none**. An entry written on the sweep branch would read
`commit: HEAD`, because its squash commit does not exist yet, and the sweep
exists to leave no `HEAD` behind: its own `--strict-resolved` check could
never pass. The sweep is bookkeeping, recorded by the entries it resolves.
The script refuses a branch that adds an entry file, both before it starts
and after the renderers run.

That makes the sweep pull request one of the reasons
`docs/fork-changes-no-entry.txt` exists: `scripts/check-entry-coverage.sh`
expects every merged pull request to leave an entry, so add the sweep's
number there with the reason once it merges.

## When it refuses

Each refusal names the check and what to do. The common ones:

- **"does not contain origin/main's tip"**: something merged after the
  branch was cut. Recreate the branch from `origin/main` and run again;
  never resolve against the old base.
- **"has no --include-head" / "no file-add resolver"**: the base predates
  the tooling the checks depend on. Sweep from a base that has it.
- **"reported unresolved entries"**: the resolver printed each one with a
  reason (an entry not added on `origin/main`, or a `fork_pr` that
  disagrees with file-add). Fix the entry, never the check.
