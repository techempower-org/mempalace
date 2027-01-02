# Contributing to MemPalace

Thanks for wanting to help. MemPalace is open source and we welcome contributions of all sizes — from typo fixes to new features.

## Getting Started

```bash
# Fork the repo on GitHub first, then clone your fork
git clone https://github.com/<your-username>/mempalace.git
cd mempalace
git remote add upstream https://github.com/MemPalace/mempalace.git

# Recommended: uv (https://docs.astral.sh/uv/) handles the venv for you
uv sync --extra dev

# Or with pip in your own venv:
# pip install -e ".[dev]"

# Activate pre-commit hooks (one-time, per clone)
pre-commit install
pre-commit install --hook-type commit-msg
```

The `pre-commit install` step is important: the repo has a
`.pre-commit-config.yaml` that pins ruff to the exact version CI uses,
but the actual git hook is per-machine and **must be installed
locally**. Without this step, you can commit code that passes your
local lint (using whatever ruff version you happen to have installed)
but fails CI on push.

The second `--hook-type commit-msg` install activates the
`conventional-pre-commit` hook, which validates commit-message format
(`feat:`, `fix:`, `refactor:`, etc.) at commit time. Pre-commit's
default `install` only wires the `pre-commit` stage, so commit-msg
hooks need explicit opt-in.

### Conventional commit format

Commits must follow [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>[optional scope]: <description>

[optional body]

[optional footer]
```

Allowed types (defaults from `conventional-pre-commit`):
`feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `perf`, `build`,
`ci`, `style`, `revert`. Scope is optional — `feat(cli): ...` and
`feat: ...` both pass.

`git revert` produces a `Revert "<original subject>"` message that
won't match the regex. Either reword the revert with `git revert
--edit` to a conventional form (e.g. `revert: feat: bad commit`), or
skip the hook for a single commit with `SKIP=conventional-pre-commit
git revert <sha>`. Likewise, conflicted merges generate a `Merge
branch ...` message — fast-forward and squash merges aren't affected;
PR merges via GitHub UI bypass local hooks entirely.

## Running Tests

```bash
uv run pytest tests/ -v
```

All tests must pass before submitting a PR. Tests should run without API keys or network access.

### Running the suite outside CI

Two things CI gives you for free and a local or lane-host run doesn't:

- **A venv of its own.** CI runs `pip install -e ".[dev]"` into a clean venv. Don't build a test venv by layering
  another environment's site-packages onto it (a `.pth` file pointing at a second venv). The `tests/test_init.py`
  checks of how `mempalace` filters `sys.path` then see the foreign entries and fail. On 2026-11-21 a layered venv
  produced 21 false failures, all of which passed in a clean `.[dev]` venv on the same commit.
- **Enough file descriptors.** The full suite holds more than 1,024 files open at once. GitHub's runners allow
  65,536, but a non-interactive ssh session often gets 1,024, and the run dies a few percent in with
  `OSError: [Errno 24] Too many open files`. Raise the soft limit first: `ulimit -n 65536`.

The postgres backend's live tests (`tests/test_backends_postgres.py`) skip unless `TEST_POSTGRES_DSN` points at a
throwaway database with the `vector` and `pg_trgm` extensions. With Docker, `scripts/live-pg/with-postgres.sh <command>`
runs a command against one built like CI's (loopback only, removed with its volume afterwards), and
`scripts/live-pg/red-green.sh <fix-ref> <base-ref> <test-path> [<test-id>...]` checks that a live test passes at a fix
and fails at its base.

### Property-based tests (optional)

`hypothesis` is available in the dev extras for property-based tests:

```python
from hypothesis import given, strategies as st

@given(st.text(min_size=1, max_size=40))
def test_function_never_fabricates_output_on_random_input(s):
    # ... property that must hold for ANY string in the strategy
```

Hypothesis generates hundreds of inputs per test and shrinks failing
cases to a minimal counterexample. Useful any time a function returns
`Optional[X]` or has a wide input domain — it catches the failure-space
gaps that hand-written positive tests miss.

## Running Benchmarks

```bash
# Quick test (20 questions, ~30 seconds)
uv run python benchmarks/longmemeval_bench.py /path/to/longmemeval_s_cleaned.json --limit 20

# Full benchmark (500 questions, ~5 minutes)
uv run python benchmarks/longmemeval_bench.py /path/to/longmemeval_s_cleaned.json
```

See [benchmarks/README.md](benchmarks/README.md) for data download instructions and reproduction guide.

## Project Structure

```
mempalace/          ← core package (see mempalace/README.md for module guide)
benchmarks/         ← reproducible benchmark runners
hooks/              ← Claude Code auto-save hooks
examples/           ← usage examples
tests/              ← test suite
assets/             ← logo + brand
```

## PR Guidelines

1. Fork the repo and create a feature branch: `git checkout -b feat/my-thing`
2. Write your code
3. Add or update tests if applicable
4. Run `uv run pytest tests/ -v` — everything must pass
5. Commit with a clear message following [conventional commits](https://www.conventionalcommits.org/):
   - `feat: add Notion export format`
   - `fix: handle empty transcript files`
   - `docs: update MCP tool descriptions`
   - `bench: add LoCoMo turn-level metrics`
6. Push to your fork and open a PR against `develop`

## Branching Model

- **Feature and fix PRs should target `develop`.** This is the integration branch where all day-to-day work lands.
- **`main` is reserved for tagged, stable releases.** Releases are promoted by merging `develop` into `main` (e.g., `v3.7.0`, `v3.6.0`).
- Only emergency hotfixes should branch directly off — and target — `main`.

## Checking release versions

Before preparing a release, run the same consistency check as CI:

```bash
python scripts/check_versions.py
```

The checker compares thirteen version values in eleven files, using
`mempalace/version.py` as the reference: `pyproject.toml`, the Claude, Codex and
DSH manifests, the OpenClaw skill frontmatter, the README version badge, the
editable MemPalace entry in `uv.lock`, the Cargo workspace version, and the three
MemPalace workspace-package entries in `Cargo.lock`. Other dependency versions
are outside this check.

It reports missing, ambiguous or mismatched entries and exits with a nonzero
status. It reads the release files without modifying them. On Python 3.9 or
3.10, it uses the `tomli` dependency installed with MemPalace; newer Python
versions use the standard library TOML parser.

The Version Guard workflow runs this check when guarded files change and on
`v*` tag pushes. Stable tags must also match the reference version; prerelease
tags retain their existing exemption from that tag comparison. Release-version
edits remain a separate release-preparation step.

## Code Style

- **Formatting**: [Ruff](https://docs.astral.sh/ruff/) with 100-char line limit (configured in `pyproject.toml`)
- **Naming**: `snake_case` for functions/variables, `PascalCase` for classes
- **Docstrings**: on all modules and public functions
- **Type hints**: where they improve readability
- **Dependencies**: minimize. ChromaDB + PyYAML only. Don't add new deps without discussion.

## Good First Issues

Check the [Issues](https://github.com/MemPalace/mempalace/issues) tab. Great starting points:

- **New chat formats**: Add import support for Cursor, Copilot, or other AI tool exports
- **Room detection**: Improve pattern matching in `room_detector_local.py`
- **Tests**: Increase coverage — especially for `knowledge_graph.py` and `palace_graph.py`
- **Entity detection**: Better name disambiguation in `entity_detector.py`
- **Docs**: Improve examples, add tutorials

## Architecture Decisions

If you're planning a significant change, open an issue first to discuss the approach. Key principles:

- **Verbatim first**: Never summarize user content. Store exact words.
- **Local first**: Everything runs on the user's machine. No cloud dependencies.
- **Zero API by default**: Core features must work without any API key.
- **Palace structure is scoping, not magic**: Wings, halls, and rooms act as metadata filters in the underlying vector store. They keep retrieval predictable when a palace holds many unrelated projects or people. Respect the hierarchy — but don't present it as a novel retrieval mechanism.

## Community

- **Discord**: [Join us](https://discord.com/invite/ycTQQCu6kn)
- **Issues**: Bug reports and feature requests welcome
- **Questions and ideas**: Please use Discord or open an issue while GitHub Discussions are not enabled for this repo

## License

MIT — your contributions will be released under the same license.

## Git identity for contributions

Before pushing commits, verify that Git is configured with an email address that GitHub can associate with your account:

```bash
git config user.name
git config user.email
```

This is especially important when commits are created through agentic coding tools or automation, because those tools may not inherit your normal shell Git configuration. Avoid placeholder values such as `your@email.com` or localized template text; unresolved author emails can create avoidable provenance and SBOM review friction for downstream users.

