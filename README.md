# NEXUS
Distributed workflow execution engine with durable scheduling, fault-tolerant workers and visual orchestration

## Status

**M0 foundation.** The local stack provides a control plane, dependency readiness, a versioned database baseline, and a live dashboard. Scheduling, workflow submission, worker execution, and TraceForce integration are later milestones.

```mermaid
flowchart LR
    Browser["Local operator"] -->|"127.0.0.1:3001"| Web["React + Nginx"]
    Operator["Local API client"] -->|"127.0.0.1:8766"| API["FastAPI"]
    Web -->|"/api/readyz · edge network"| API
    subgraph Data["Private data network"]
        DB[("PostgreSQL · authoritative state")]
        Redis[("Redis · future notifications")]
        Migration["One-shot Alembic migration"] --> DB
    end
    API -->|"SELECT 1"| DB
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

Open [the dashboard](http://127.0.0.1:3001/) locally. Add `NEXUS_API_PORT` or `NEXUS_WEB_PORT` to the generated `.env` to change host ports. Containers keep their internal ports, so the dashboard proxy works with either host port setting.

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

The dashboard uses `/api/readyz` on its own origin. Its initial and failed-request states show unknown dependency status. A valid 503 shows the component statuses returned by the API. The dashboard checks again ten seconds after each completed request and supports manual refresh.

## Tests

```bash
uv sync --locked
uv run --locked ruff format --check
uv run --locked ruff check
uv run --locked mypy
uv run --locked pytest
(cd web && npm ci && npm run lint && npm run typecheck && npm test && npm run build)
bash scripts/smoke.sh
```

The smoke command owns a disposable Compose project and temporary credentials. Run it with the default ports free, or set `NEXUS_SMOKE_API_PORT` and `NEXUS_SMOKE_WEB_PORT`. See [CONTRIBUTING.md](CONTRIBUTING.md) for tool versions and verification details.

## Trust boundary

M0 is for one operator on a trusted local Docker host. Only the API and dashboard bind host ports, both on loopback. API and dashboard access is unauthenticated, internal service traffic uses the local Docker network without TLS, and users with Docker access can inspect container configuration. Public and multi-tenant deployment are outside the design. See [architecture](docs/architecture.md) and the [M0 ADR](docs/adr/0001-local-foundation.md).

## Roadmap

| Milestone | Scope |
| --- | --- |
| M0 | Reproducible local engineering foundation |
| M1 | Immutable, versioned DAG definitions and validation |
| M2 | Durable scheduling and task readiness |
| M3 | Worker claims, leases, and fencing |
| M4 | Retries, recovery, and allowlisted deterministic task handlers |
| M5 | Workflow visibility and operator controls |
| M6 | TraceForce integration |
| M7 | End-to-end hardening and operational validation |

M1–M7 are proposed sequencing for future work. Licensing is pending a maintainer decision.
