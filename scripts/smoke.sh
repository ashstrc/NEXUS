#!/usr/bin/env bash
# Owns a fresh random Compose project and deletes only that project's test data.
set -euo pipefail
cd "$(dirname "$0")/.."

tmp="$(mktemp -d)"
project="nexus-m4-$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
compose=(docker compose --project-name "$project" --env-file "$tmp/.env" -f compose.yaml)
unset NEXUS_POSTGRES_PASSWORD NEXUS_POSTGRES_ADMIN_PASSWORD NEXUS_REDIS_PASSWORD
export NEXUS_API_PORT="${NEXUS_SMOKE_API_PORT:-8766}"
export NEXUS_WEB_PORT="${NEXUS_SMOKE_WEB_PORT:-3001}"
export NEXUS_PROBE_TIMEOUT=1.0
api="http://127.0.0.1:$NEXUS_API_PORT"
web="http://127.0.0.1:$NEXUS_WEB_PORT"
cleanup() {
  status=$?
  set +e
  if [[ -f "$tmp/.env" ]]; then
    if (( status != 0 )); then
      "${compose[@]}" ps --all
      "${compose[@]}" logs --tail=30 | sed -E 's/[0-9a-f]{64}/[redacted]/g'
    fi
    "${compose[@]}" down --volumes --timeout 10
    down_status=$?
    if (( status == 0 )); then status=$down_status; fi
    # The API image is named per project, like the automatically named web image.
    docker image rm "$project-api:local" "$project-web" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$tmp"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

expect_http() {
  local url="$1" expected_status="$2" expected_body="$3" result
  result="$(curl --noproxy '*' --max-time 3 -sS -o "$tmp/body" -w '%{http_code} %{time_total}' "$url")"
  [[ "${result%% *}" == "$expected_status" ]] || {
    printf 'Unexpected HTTP status from %s (%s)\n' "$url" "${result%% *}" >&2
    return 1
  }
  python3 - "$tmp/body" "$expected_body" <<'PY'
import json
import sys
from pathlib import Path

if json.loads(Path(sys.argv[1]).read_text()) != json.loads(sys.argv[2]):
    sys.exit("Unexpected response body")
PY
  printf 'GET %s → %s s\n' "$url" "$result"
}

sql() {
  "${compose[@]}" exec -T db sh -ec 'PGPASSWORD=$NEXUS_POSTGRES_PASSWORD exec psql -XwAtq -v ON_ERROR_STOP=1 -h 127.0.0.1 -U nexus -d nexus -c "$1"' sh "$1"
}

redis() {
  "${compose[@]}" exec -T redis sh -ec 'REDISCLI_AUTH=$NEXUS_REDIS_PASSWORD exec redis-cli --raw "$@"' sh "$@"
}

echo "Starting disposable project $project"
touch "$tmp/missing.env"
if docker compose --project-name "$project" --env-file "$tmp/missing.env" -f compose.yaml config --quiet >"$tmp/invalid" 2>&1; then
  echo "Compose unexpectedly accepted missing credentials" >&2
  exit 1
fi
grep -Eq 'NEXUS_(POSTGRES(_ADMIN)?|REDIS)_PASSWORD' "$tmp/invalid"
echo "Missing credentials rejected during Compose interpolation."

python3 scripts/init_env.py "$tmp/.env"
"${compose[@]}" config --quiet
"${compose[@]}" config --format json | python3 scripts/check_compose.py
"${compose[@]}" build
if "${compose[@]}" run --rm --no-deps -e NEXUS_REDIS_PASSWORD=changeme config >"$tmp/invalid" 2>&1; then
  echo "Preflight unexpectedly accepted a default password" >&2
  exit 1
fi
grep -q 'Invalid NEXUS configuration' "$tmp/invalid"
echo "Default credentials rejected by the preflight container."

# Apply the actual M0 revision first, then start normally against the same volume.
"${compose[@]}" up --detach --wait --wait-timeout 45 db
"${compose[@]}" run --rm --no-deps migrate alembic upgrade 0001_baseline
[[ "$(sql 'SELECT version_num FROM alembic_version')" == 0001_baseline ]]
sql "CREATE TABLE smoke_marker (value text NOT NULL); INSERT INTO smoke_marker VALUES ('durable');"
"${compose[@]}" run --rm --no-deps migrate alembic upgrade 0002_workflows
[[ "$(sql 'SELECT version_num FROM alembic_version')" == 0002_workflows ]]
"${compose[@]}" up --detach --wait --wait-timeout 45 redis
# Exercise the preserved reference API against the populated M1 schema before
# the normal migration service applies M3. Only this disposable stack uses --no-deps.
"${compose[@]}" up --detach --no-deps --wait --wait-timeout 45 api web
python3 scripts/reference_examples.py --api "$api" --web "$web" --save "$tmp/m1-runs.json"
m1_digest() {
  sql "SELECT md5(json_build_array(
    (SELECT json_agg(v ORDER BY id) FROM workflow_versions v),
    (SELECT json_agg(r ORDER BY id) FROM workflow_runs r),
    (SELECT json_agg(t ORDER BY run_id, position) FROM task_results t)
  )::text)"
}
m1_before="$(m1_digest)"
m1_key="$(sql 'SELECT idempotency_key FROM workflow_runs ORDER BY id LIMIT 1')"
m1_version="$(sql 'SELECT version_id FROM workflow_runs ORDER BY id LIMIT 1')"

"${compose[@]}" run --rm --no-deps migrate alembic upgrade 0003_distributed
[[ "$(sql 'SELECT version_num FROM alembic_version')" == 0003_distributed ]]
sql "$(cat tests/fixtures/populated_m2.sql)"
m2_digest() {
  sql "SELECT md5(json_build_array(
    (SELECT json_build_array(id, version_id, idempotency_key, status, created_at, reconcile_at, started_at, finished_at)
     FROM distributed_runs WHERE idempotency_key = 'smoke-m2-terminal'),
    (SELECT json_agg(json_build_array(t.position, t.task_id, t.depends_on, t.status,
       t.worker_id, t.claim_token, t.claim_deadline, t.ready_at, t.started_at, t.finished_at, t.output, t.error_code)
       ORDER BY t.position)
     FROM distributed_tasks t JOIN distributed_runs r ON r.id = t.run_id
     WHERE r.idempotency_key = 'smoke-m2-terminal')
  )::text)"
}
m2_before="$(m2_digest)"

"${compose[@]}" up --detach --wait --wait-timeout 90
[[ "$(sql 'SELECT version_num FROM alembic_version')" == 0004_attempts ]]
[[ "$(sql 'SELECT value FROM smoke_marker')" == durable ]]
[[ "$(curl --noproxy '*' --max-time 8 -sS -o /dev/null -w '%{http_code}' \
  -H 'Content-Type: application/json' -H "Idempotency-Key: $m1_key" \
  --data "{\"version_id\":\"$m1_version\"}" "$api/v1/runs")" == 200 ]]
[[ "$(m1_digest)" == "$m1_before" ]]
python3 scripts/reference_examples.py --api "$api" --web "$web" --verify "$tmp/m1-runs.json"
[[ "$(m2_digest)" == "$m2_before" ]]
python3 - "$api" "$web" "$tmp/recovered.json" <<'PY'
import json
import sys
from pathlib import Path
from scripts.distributed_examples import ROUTE, await_run
from scripts.reference_examples import http

api, web, saved = sys.argv[1:]
legacy_id = "4d2872fe-ca51-416a-8360-0b66ca18c000"
active_id = "4d2872fe-ca51-416a-8360-0b66ca18c001"
legacy = http(api, f"{ROUTE}/{legacy_id}")
assert all([a["status"] for a in t["attempts"]] == ["succeeded"] for t in legacy["tasks"])
assert all(t["attempts"][0]["execution_deadline"] is None for t in legacy["tasks"])
for key, run_id in (("smoke-m2-terminal", legacy_id), ("smoke-m2-active", active_id)):
    replay = http(api, ROUTE, {"version_id": legacy["version_id"]}, key)
    assert replay["id"] == run_id
recovered = await_run(api, active_id)
assert recovered["status"] == "succeeded"
left = recovered["tasks"][1]
old, new = left["attempts"]
assert old["status"] == "worker_lost" and new["status"] == "succeeded"
assert old["execution_deadline"] is None and new["execution_deadline"] is not None
assert old["worker_id"] != new["worker_id"]
assert recovered["tasks"][3]["output"] == {"left": 3, "right": 7}
assert http(web + "/api", f"{ROUTE}/{active_id}") == recovered
Path(saved).write_text(json.dumps([legacy, recovered]))
print("Populated M2 upgraded in place; same-key replay, historical attempts and recovered ownership verified.")
PY
echo "Populated M1 version snapshots, results and same-key replay preserved."
ready='{"status":"ready","dependencies":{"postgres":"up","redis":"up"}}'
alive='{"status":"alive"}'
expect_http "$api/healthz" 200 "$alive"
expect_http "$api/version" 200 '{"service":"nexus-control-plane","version":"0.5.0","milestone":"M4"}'
expect_http "$api/readyz" 200 "$ready"
expect_http "$web/api/readyz" 200 "$ready"
curl --noproxy '*' --max-time 3 -fsS "$web/" -o "$tmp/index.html"
grep -Fq '<title>NEXUS · Workflow workspace</title>' "$tmp/index.html"
echo "Dashboard HTML served successfully."

[[ "$("${compose[@]}" port api 8766)" == "127.0.0.1:$NEXUS_API_PORT" ]]
[[ "$("${compose[@]}" port web 8080)" == "127.0.0.1:$NEXUS_WEB_PORT" ]]
for service in db redis scheduler; do
  container="$("${compose[@]}" ps -q "$service")"
  [[ "$(docker inspect --format '{{len .HostConfig.PortBindings}}' "$container")" == 0 ]]
done
for service in api web redis scheduler; do
  [[ "$("${compose[@]}" exec -T "$service" id -u)" =~ ^[1-9][0-9]*$ ]]
done
mapfile -t workers < <("${compose[@]}" ps -q worker)
[[ "${#workers[@]}" == 2 ]]
for worker in "${workers[@]}"; do
  [[ "$(docker exec "$worker" id -u)" =~ ^[1-9][0-9]*$ ]]
  [[ "$(docker inspect --format '{{len .HostConfig.PortBindings}}' "$worker")" == 0 ]]
  docker exec "$worker" sh -ec 'test -z "${NEXUS_POSTGRES_ADMIN_PASSWORD+x}"'
done
[[ "$("${compose[@]}" exec -T db head -1 /proc/1/status)" == $'Name:\tpostgres' ]]
"${compose[@]}" exec -T db awk '/^Uid:/ { ok=($2 != 0) } END { exit !ok }' /proc/1/status
[[ "$(sql "SELECT rolsuper FROM pg_roles WHERE rolname = current_user")" == "f" ]]
[[ "$("${compose[@]}" exec -T redis redis-cli --raw ping)" == NOAUTH* ]]
if "${compose[@]}" exec -T db env PGPASSWORD=invalid psql -XwAtq -h 127.0.0.1 -U nexus -d nexus -c 'SELECT 1' >"$tmp/bad-auth" 2>&1; then
  echo "PostgreSQL unexpectedly accepted a bad password" >&2
  exit 1
fi
grep -q 'password authentication failed' "$tmp/bad-auth"
echo "Runtime loopback bindings, non-root processes and datastore authentication verified."

for service in redis db; do
  "${compose[@]}" stop "$service"
  if [[ "$service" == "redis" ]]; then
    unavailable='{"status":"unavailable","dependencies":{"postgres":"up","redis":"down"}}'
  else
    unavailable='{"status":"unavailable","dependencies":{"postgres":"down","redis":"up"}}'
  fi
  expect_http "$api/readyz" 503 "$unavailable"
  expect_http "$api/healthz" 200 "$alive"
  expect_http "$web/api/readyz" 503 "$unavailable"
  if [[ "$service" == "redis" ]]; then
    python3 scripts/reference_examples.py --api "$api" --web "$web" --save "$tmp/runs.json"
    python3 -m scripts.distributed_examples --api "$api" --web "$web" --save "$tmp/distributed.json"
  fi
  "${compose[@]}" up --detach --no-deps --wait --wait-timeout 45 "$service"
  expect_http "$api/readyz" 200 "$ready"
  expect_http "$web/api/readyz" 200 "$ready"
done

[[ "$(curl --noproxy '*' --max-time 3 -sS -o /dev/null -w '%{http_code}' -X POST "$web/api/v1/workflows")" == 403 ]]
[[ "$(curl --noproxy '*' --max-time 3 -sS -o /dev/null -w '%{http_code}' "$web/api/version")" == 404 ]]
[[ "$(curl --noproxy '*' --max-time 3 -sS -o /dev/null -w '%{http_code}' -H 'Host: foreign.example' "$web/")" == 421 ]]
[[ "$(curl --noproxy '*' --max-time 3 -sS -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -H 'Origin: http://foreign.example' --data '{}' "$api/v1/workflows")" == 403 ]]
[[ "$(curl --noproxy '*' --max-time 3 -sS -o /dev/null -w '%{http_code}' -X POST "$web/api/v1/distributed-runs")" == 403 ]]
[[ "$("${compose[@]}" ps -q worker | sort)" == "$(printf '%s\n' "${workers[@]}" | sort)" ]]
python3 -m scripts.distributed_examples --api "$api" --web "$web"
[[ "$(redis XLEN nexus:m2:wakeups)" -gt 0 ]]
cut -d= -f2 "$tmp/.env" > "$tmp/credentials"
"${compose[@]}" logs --no-color > "$tmp/runtime.log"
if grep -Fq -f "$tmp/credentials" "$tmp/runtime.log"; then
  echo "A disposable credential appeared in runtime logs" >&2
  exit 1
fi
[[ "$(curl --noproxy '*' --max-time 3 -sS -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' --data '{}' "$web/api/v1/distributed-runs/4d2872fe-ca51-416a-8360-0b66ca18c001/cancel")" == 404 ]]
python3 -m scripts.recovery_examples --api "$api" --web "$web"
[[ "$(redis SET nexus:smoke durable)" == "OK" ]]
"${compose[@]}" down --timeout 10
"${compose[@]}" up --detach --wait --wait-timeout 90
[[ "$(sql 'SELECT version_num FROM alembic_version')" == 0004_attempts ]]
[[ "$(sql 'SELECT value FROM smoke_marker')" == durable ]]
[[ "$(redis GET nexus:smoke)" == durable ]]
expect_http "$web/api/readyz" 200 "$ready"
python3 scripts/reference_examples.py --api "$api" --web "$web" --verify "$tmp/runs.json"
python3 scripts/reference_examples.py --api "$api" --web "$web" --verify "$tmp/m1-runs.json"
python3 -m scripts.distributed_examples --api "$api" --web "$web" --verify "$tmp/distributed.json"
python3 -m scripts.distributed_examples --api "$api" --web "$web" --verify "$tmp/recovered.json"
echo "Migration revision, storage markers, run histories and recovery attempts survived container recreation."
if [[ "${NEXUS_SMOKE_BROWSER:-0}" == 1 ]]; then
  export NEXUS_E2E_API="$api" NEXUS_E2E_WEB="$web"
  export NEXUS_E2E_PROJECT="$project" NEXUS_E2E_ENV="$tmp/.env"
  (cd web && npm run test:browser)
fi
echo "Compose smoke passed."
