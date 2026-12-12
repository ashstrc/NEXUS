#!/usr/bin/env bash
# Run against fresh disposable PostgreSQL and Redis on random loopback ports.
set -euo pipefail
cd "$(dirname "$0")/.."

tmp="$(mktemp -d)"
container="nexus-m2-pg-$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
redis_container="$container-redis"
cleanup() {
  docker rm --force --volumes "$container" "$redis_container" >/dev/null 2>&1 || true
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
redis_image="$(docker compose config --images | awk '/^redis:/')"
# Use a chosen loopback port so Docker re-publishes the same port after stop/start.
redis_port="$(python3 - <<'PORT'
import socket
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    print(listener.getsockname()[1])
PORT
)"
docker run --detach --name "$redis_container" --publish "127.0.0.1:$redis_port:6379" \
  --user redis -e NEXUS_REDIS_PASSWORD --entrypoint /bin/sh "$redis_image" -ec '
    umask 077
    printf "requirepass %s\nappendonly yes\n" "$NEXUS_REDIS_PASSWORD" > /tmp/nexus-test.conf
    exec redis-server /tmp/nexus-test.conf
  ' >/dev/null
for ((attempt = 0; attempt < 40; attempt++)); do
  if docker exec "$redis_container" sh -ec 'REDISCLI_AUTH=$NEXUS_REDIS_PASSWORD redis-cli --raw ping | grep -qx PONG' 2>/dev/null; then
    break
  fi
  sleep 1
done
(( attempt < 40 ))
export NEXUS_TEST_REDIS_CONTAINER="$redis_container"
export NEXUS_TEST_REDIS_PORT="$redis_port"
uv run --locked alembic upgrade head
NEXUS_TEST_POSTGRES=1 uv run --locked pytest -m postgres "$@"
