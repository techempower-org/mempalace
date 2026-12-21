#!/usr/bin/env bash
# Launch the KG backfill TUI dashboard in a Wave Terminal block.
# Renders live progress via familiar.realm.watch wave-block.py in custom mode.

set -euo pipefail

cd "$(dirname "$0")/.."

# DSN for the production mempalace postgres. Provide via one of:
#   1. Pre-set MEMPALACE_POSTGRES_DSN in the calling shell
#   2. Operator-local env file at ~/.mempalace/dsn.env (gitignored)
#   3. The daemon's own env file (PALACE_DAEMON_ENV, default ~/.config/palace-daemon/env): only its
#      MEMPALACE_POSTGRES_DSN= line is read; the file is not sourced. This is the DSN the daemon uses, so there
#      is no second copy to rotate. (A vault item named here before never existed: no item holds a DSN.)
DAEMON_ENV="${PALACE_DAEMON_ENV:-$HOME/.config/palace-daemon/env}"
if [ -z "${MEMPALACE_POSTGRES_DSN:-}" ]; then
  if [ -r "$HOME/.mempalace/dsn.env" ]; then
    # shellcheck source=/dev/null
    . "$HOME/.mempalace/dsn.env"
  elif [ -r "$DAEMON_ENV" ]; then
    # The last assignment wins, as it would when the file is sourced; indentation and trailing blanks are allowed.
    dsn="$(sed -n -E 's/^[[:space:]]*(export[[:space:]]+)?MEMPALACE_POSTGRES_DSN=//p' "$DAEMON_ENV" | tail -n 1)"
    dsn="${dsn%"${dsn##*[![:space:]]}"}"
    # Remove one matching outer quote pair only; quotes inside the DSN (dbname='x') stay.
    case "$dsn" in
      \"*\" | \'*\') dsn="${dsn:1:${#dsn}-2}" ;;
    esac
    MEMPALACE_POSTGRES_DSN="$dsn"
  fi
fi
if [ -z "${MEMPALACE_POSTGRES_DSN:-}" ]; then
  echo "MEMPALACE_POSTGRES_DSN not set." >&2
  echo "Either export it, write it to ~/.mempalace/dsn.env, or run where the daemon env file is readable ($DAEMON_ENV)." >&2
  exit 1
fi
export MEMPALACE_POSTGRES_DSN

# Locate the wave-block.py renderer and the python venv.
WAVE_BLOCK="$HOME/Projects/familiar.realm.watch/ops/scripts/wave-block.py"
PY="$PWD/.venv/bin/python"

exec python3 "$WAVE_BLOCK" custom \
  --title "KG TRIPLE EXTRACTION" \
  --cmd "$PY $PWD/scripts/kg-backfill-status.py" \
  --interval 5
