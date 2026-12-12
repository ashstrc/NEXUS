# NEXUS
Local-first workflow execution engine

## Status

**M4 visual workflow workspace.** Design and validate a DAG, publish an immutable version, and run it through the distributed engine. The workspace displays live task states, retry eligibility and committed attempts.

```mermaid
flowchart LR
    Browser["Local operator"] -->|"127.0.0.1:3001"| Web["React + Nginx"]
    Operator["Local API client"] -->|"127.0.0.1:8766"| API["FastAPI"]
    Web -->|"/api/readyz and /api/v1 reads"| API
    subgraph Data["Private data network"]
        DB[("PostgreSQL · authoritative state")]
        Redis[("Redis · wake-up hints")]
        Migration["One-shot Alembic migration"] --> DB
        Scheduler["Scheduler"] --> DB
        Workers["Worker processes"] --> DB
        Scheduler <--> Redis
        Workers <--> Redis
    end
    API -->|"Versions, runs, readiness"| DB
    API -->|"PING"| Redis
```

## Quick start

Use Docker Engine 28 or later with the Compose v2 plugin (2.24 or later), BuildKit, Python 3.12 for credential generation, and curl. Docker Engine 28 includes a fix for localhost publishing on the same L2 segment. The first build downloads the pinned images and packages from public registries. The running stack uses local services.

```bash
git clone https://github.com/ashstrc/NEXUS.git
cd NEXUS
python3 scripts/init_env.py
docker compose config --quiet
docker compose build
docker compose up --detach --wait --wait-timeout 90
curl --fail http://127.0.0.1:8766/healthz
curl --fail http://127.0.0.1:8766/readyz
curl --fail http://127.0.0.1:8766/version
```

Open [the workspace](http://127.0.0.1:3001/) locally. Add `NEXUS_API_PORT` or `NEXUS_WEB_PORT` to the generated `.env` to change host ports. Containers keep their internal ports, so the dashboard proxy works with either host port setting.

`docker compose down` stops the stack and retains the PostgreSQL and Redis volumes. Keep the generated `.env` with its volumes. Changing the PostgreSQL passwords in the file after initialization requires corresponding role changes in the running database.

## API

| Request | Contract |
| --- | --- |
| `GET /healthz` | HTTP 200 with `{"status":"alive"}` when the API can answer. The handler performs zero datastore operations. |
| `GET /readyz` | Runs authenticated PostgreSQL `SELECT 1` and Redis `PING` concurrently with independent one-second deadlines by default. HTTP 200 requires both checks to pass. HTTP 503 reports the failed dependencies using only `up` and `down`. |
| `GET /version` | Static metadata for service name, application version, and milestone. |

For example, the readiness response while Redis is stopped is:

```json
{"status":"unavailable","dependencies":{"postgres":"up","redis":"down"}}
```

The workspace uses `/api/readyz` on its own origin. Its initial and failed-request states show unknown dependency status. A valid 503 shows the component statuses returned by the API. The dashboard checks again ten seconds after each completed request and supports manual refresh.

## Build and run workflows

Select **Use diamond template** to create a draft. Set its name, validate it, and publish v1. **Run published version** submits the selected version and opens live distributed history. Select **Edit as draft** to create a later version. **System & reference** shows readiness and synchronous run history. [Visual walkthrough, browser checks and upgrade](docs/workspace.md)

## Run synthetic workflows from the CLI

```bash
python3 scripts/reference_examples.py --web http://127.0.0.1:3001
```

Two versions run in the same order, `source, left, right, join`. Version 1 succeeds and `join` outputs `{"left":3,"right":7}`. Version 2 shows `left` failed, `right` succeeded, and `join` skipped. Open the dashboard and select the printed workflow and run IDs. Restarting the containers with the same volumes retains the versions and run results. [API paths, limits and retry behavior](docs/workflows-v1.md)

Run the same diamonds with distributed workers:

```bash
python3 -m scripts.distributed_examples --web http://127.0.0.1:3001
```

Compose starts one scheduler and two worker replicas by default. Use `--scale worker=1` with `docker compose up --detach --wait` for one worker. For an M2 upgrade, run `docker compose down` with the existing configuration before switching to M3. Keep the same project name, `.env` and named volumes. Build the new images and start normally. Alembic imports legacy claim history before any M3 worker starts. [Distributed API, example output and process-level verification](docs/distributed-v1.md)

Observe retry eligibility and cancel an active synthetic run with `python3 -m scripts.recovery_examples --web http://127.0.0.1:3001`. Reproduce a worker kill and recovery with `bash scripts/test_postgres.sh -s -k process_level_recovery_and_cooperative_stop`. [M3 state transitions and safe upgrade](docs/adr/0003-recovery.md)

## Tests

```bash
uv sync --locked
uv run --locked ruff format --check
uv run --locked ruff check
uv run --locked mypy
uv run --locked pytest -m "not postgres"
bash scripts/test_postgres.sh
(cd web && npm ci && npm run lint && npm run typecheck && npm test && npm run build)
bash scripts/smoke.sh
```

The smoke command owns a disposable Compose project and temporary credentials. Run it with the default ports free, or set `NEXUS_SMOKE_API_PORT` and `NEXUS_SMOKE_WEB_PORT`. See [CONTRIBUTING.md](CONTRIBUTING.md) for tool versions and verification details.

## Trust boundary

NEXUS is for one operator on a trusted local Docker host. Only the API and dashboard bind host ports, both on loopback. API and dashboard access is unauthenticated, internal service traffic uses the local Docker network without TLS, and users with Docker access can inspect container configuration. Public and multi-tenant deployment are outside the design. See [architecture](docs/architecture.md) and the [M0 ADR](docs/adr/0001-local-foundation.md).

## Roadmap

| Milestone | Scope |
| --- | --- |
| M0 | Local engineering foundation |
| M1 | Immutable workflow versions, validation, reference execution and durable history |
| M2 | Durable scheduling and distributed workers |
| M3 | Retries, renewable ownership, timeouts, cancellation and broader crash recovery |
| M4 | Visual workflow builder and monitoring |
| M5 | Scheduled workflows and operator and version management |
| M6 | Reliability experiments and TraceForce integration |
| M7 | Hardening and release |

Licensing is pending maintainer approval.
