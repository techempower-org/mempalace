#!/usr/bin/env bash
# with-postgres.sh — run one command against a throwaway Postgres, then remove it.
#
# The live postgres tests (tests/test_backends_postgres.py and the others gated on TEST_POSTGRES_DSN) skip without a
# database. This starts CI's test-postgres recipe in Docker (.github/workflows/ci.yml): apache/age:release_PG16_1.6.0
# with postgresql-16-pgvector installed and the vector and age extensions created (pg_trgm too, when it loads). It
# listens on 127.0.0.1 only, on a port the OS picks, with a random password; runs the command with TEST_POSTGRES_DSN in
# its environment; and removes the container and its volumes on exit, whatever the result. The DSN is never printed:
# the command's output has the password masked.
#
# Usage:
#   scripts/live-pg/with-postgres.sh [--] <command> [args...]
#   scripts/live-pg/with-postgres.sh .venv/bin/python -m pytest -q tests/test_backends_postgres.py
#
# Environment:
#   LIVE_PG_IMAGE        image to run (default apache/age:release_PG16_1.6.0)
#   LIVE_PG_AVOID_PORTS  space-separated ports the throwaway must never take (e.g. a real server's); refused if picked
#   PYTHON               interpreter used to pick a free port and a password (default python3)
#
# Exit: the command's status; 3-7 when the database could not be set up (nothing is run then).
# The last line is always "container <name> removed: <n> left; its volumes: <n> of <m> left".
set -u

[ "${1:-}" = "--" ] && shift
if [ $# -eq 0 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    sed -n '2,/^set -u/p' "$0" | sed 's/^# \{0,1\}//; /^set -u/d'
    [ $# -eq 0 ] && exit 2 || exit 0
fi

image=${LIVE_PG_IMAGE:-apache/age:release_PG16_1.6.0}
py=${PYTHON:-python3}
name="mempalace-livepg-$(date +%Y%m%d%H%M%S)-$$"
vols=""

# shellcheck disable=SC2317,SC2329  # run by the EXIT trap, which shellcheck does not follow (SC2329 is 0.11+'s code for it)
cleanup() {
    # -v: the image declares a data volume, and without it every run would leave one behind
    if [ -z "$vols" ]; then
        vols=$(docker inspect -f '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}' "$name" 2>/dev/null)
    fi
    docker rm -fv "$name" >/dev/null 2>&1
    local vleft=0 v total
    for v in $vols; do
        docker volume inspect "$v" >/dev/null 2>&1 && vleft=$((vleft + 1))
    done
    # shellcheck disable=SC2086  # one word per volume name
    total=$(printf '%s\n' $vols | grep -c .)
    echo "container $name removed: $(docker ps -a --filter "name=^${name}\$" --format '{{.Names}}' | grep -c .) left;" \
        "its volumes: $vleft of $total left"
}
trap cleanup EXIT

port=$("$py" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])') || exit 3
for avoid in ${LIVE_PG_AVOID_PORTS:-}; do
    if [ "$port" = "$avoid" ]; then
        echo "with-postgres: the OS picked port $port, which LIVE_PG_AVOID_PORTS refuses; run again" >&2
        exit 3
    fi
done
pw=$("$py" -c 'import secrets; print(secrets.token_hex(16))') || exit 3

docker run -d --name "$name" -e POSTGRES_PASSWORD="$pw" -e POSTGRES_DB=mempalace_test \
    -p "127.0.0.1:$port:5432" "$image" >/dev/null || exit 4
vols=$(docker inspect -f '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}' "$name" 2>/dev/null)
echo "container $name on 127.0.0.1:$port, image $(docker image inspect --format '{{index .RepoDigests 0}}' "$image" 2>/dev/null)"

# pg_isready can answer during the image's init restart, so wait for a real query too
ready=""
for _ in $(seq 60); do
    if docker exec "$name" psql -U postgres -d mempalace_test -tAc 'select 1' >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 2
done
[ -n "$ready" ] || { echo "with-postgres: the database never answered" >&2; exit 5; }
docker exec "$name" bash -c 'set -e; apt-get update -qq; apt-get install -y -qq --no-install-recommends postgresql-16-pgvector' \
    >/dev/null 2>&1 || { echo "with-postgres: could not install pgvector" >&2; exit 6; }
create_ext() {
    docker exec "$name" psql -U postgres -d mempalace_test -v ON_ERROR_STOP=1 -qc "CREATE EXTENSION IF NOT EXISTS $1;" 2>&1
}
for ext in vector age; do
    err=$(create_ext "$ext") || { echo "with-postgres: could not create the $ext extension: $err" >&2; exit 7; }
done
# CI creates only vector and age. pg_trgm is tried too; installing pgvector can upgrade the image's server package so
# the contrib library no longer matches the running server, and then the backend skips its trigram index, as in CI.
if create_ext pg_trgm >/dev/null; then
    echo "vector, age and pg_trgm ready"
else
    echo "vector and age ready; pg_trgm did not load in this image, so the trigram index is skipped (as in CI)"
fi

export TEST_POSTGRES_DSN="postgresql://postgres:${pw}@127.0.0.1:${port}/mempalace_test"
set -o pipefail
"$@" 2>&1 | sed -u "s/${pw}/***/g"
rc=$?
exit "$rc"
