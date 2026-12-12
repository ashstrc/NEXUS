#!/usr/bin/env bash
# Run against a fresh disposable PostgreSQL container on a random loopback port.
set -euo pipefail
cd "$(dirname "$0")/.."

tmp="$(mktemp -d)"
container="nexus-m1-pg-$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
cleanup() {
  docker rm --force --volumes "$container" >/dev/null 2>&1 || true
  rm -rf -- "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

python3 scripts/init_env.py "$tmp/env"
install -m 755 scripts/postgres-init.sh "$tmp/postgres-init.sh"
set -a
source "$tmp/env"
set +a
export POSTGRES_PASSWORD="$NEXUS_POSTGRES_ADMIN_PASSWORD"
export NEXUS_POSTGRES_HOST=127.0.0.1
export NEXUS_REDIS_HOST=127.0.0.1
# No Redis service is started by this script.
export NEXUS_REDIS_PORT=1
export NEXUS_PROBE_TIMEOUT=0.2
image="$(docker compose config --images | awk '/^postgres:/')"
docker run --detach --name "$container" --publish 127.0.0.1::5432 \
  --mount "type=bind,source=$tmp/postgres-init.sh,target=/docker-entrypoint-initdb.d/10-nexus.sh,readonly" \
  -e POSTGRES_PASSWORD -e NEXUS_POSTGRES_PASSWORD \
  -e 'POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=peer' \
  "$image" postgres -c log_min_error_statement=panic >/dev/null

for ((attempt = 0; attempt < 40; attempt++)); do
  if [[ "$(docker inspect --format '{{.State.Status}}' "$container")" == exited ]]; then
    echo "Disposable PostgreSQL exited during startup" >&2
    exit 1
  fi
  if docker exec "$container" sh -ec 'PGPASSWORD=$NEXUS_POSTGRES_PASSWORD psql -XwAtq -h 127.0.0.1 -U nexus -d nexus -c "SELECT 1" | grep -qx 1' 2>/dev/null; then
    break
  fi
  sleep 1
done
(( attempt < 40 ))
port="$(docker port "$container" 5432/tcp)"
export NEXUS_POSTGRES_PORT="${port##*:}"
uv run --locked alembic upgrade head
NEXUS_TEST_POSTGRES=1 uv run --locked pytest -m postgres "$@"
