# NEXUS architecture

M0 establishes the local service topology, operational endpoints and migration baseline. M1 adds a synchronous reference DAG engine and an inspector backed by PostgreSQL. The [workflow contract](workflows-v1.md) defines HTTP resources, schema limits, ordering, statuses and idempotency semantics.

M2 adds durable distributed runs, a scheduler and independent workers on the private data network. M3 adds durable attempts, renewable ownership, fixed deadlines, retries and cancellation. Redis Streams reduces polling latency when available. [Distributed API](distributed-v1.md) · [M3 coordination](adr/0003-recovery.md)

M4 adds a React Flow workspace with in-memory drafts, server validation, immutable publication and a graph-based distributed monitor. The existing PostgreSQL schema and execution coordinator support these actions. [Browser boundary and draft design](adr/0004-browser-workspace.md)

## Startup and readiness

`config` validates the three generated passwords before the datastores start. PostgreSQL initializes the `nexus` database and non-superuser owner on a fresh volume. Both datastores report healthy only after an authenticated query or ping. The migration container acquires a transaction-scoped advisory lock and applies Alembic revisions before API startup, with a 30-second startup limit. Revision `0002_workflows` extends the M0 baseline in place, `0003_distributed` adds M2 tables, and `0004_attempts` extends M2 history in place. Stop the M2 stack before upgrading so its workers cannot mutate the new state. Preserve the PostgreSQL volume and use forward migrations. The M1 downgrade is blocked because it would discard domain data.

Docker startup gates the API on successful migration and Redis health. Scheduler and workers require successful migration and can reconcile PostgreSQL while Redis is offline. The web container waits for API liveness. Requests to `/readyz` use independent authenticated probes, with a default one-second deadline and a configurable range of 0.1–5 seconds. Dependency failures yield a small 503 response, and a recovered dependency can pass the next probe without a restart. `/healthz` measures process liveness without datastore access. Redis unavailability after startup lowers readiness while versioning, submission and history reads can continue against PostgreSQL. Redis AOF persists local Redis state with its default every-second fsync.

## M1 reference transactions

- `workflows` keeps the name and latest version number. Workflow creation writes this row and version 1 in one transaction. Creating a subsequent version locks the workflow row at READ COMMITTED, increments its number and inserts a snapshot in one transaction. The unique name and unique `(workflow_id, version)` constraint protect concurrent writes. Rollback leaves the previous number available for the next attempt.
- `workflow_versions` stores the canonical JSON, its content hash and deterministic order. A trigger guards versions against update, delete and truncate. Each snapshot pins the full dependency graph and handlers for future executions. The owning database role remains a trusted administrative boundary.
- `workflow_runs` references the exact immutable version and enforces global idempotency key uniqueness. After validation and bounded pure execution, the request atomically inserts a terminal run and all `task_results`. A competing insert waits on the unique key. If the other transaction commits, a subsequent READ COMMITTED statement sees its complete run and either returns it or reports a conflict.
- `task_results` independently stores the zero-based order, direct dependency IDs, terminal outcome and bounded JSON output or fixed error. Constraints guard the permissible row states and enforce distinct task IDs and positions per run. Application execution verifies graph-wide invariants before insertion. The API exposes terminal inserts and reads for run and task records. PostgreSQL commits records together before the service sends success.
- UUID primary keys and the version uniqueness index support the bounded keyset reads. A run lookup returns at most 64 task rows ordered by position. UTC wall-clock timestamps describe the run interval, and logical task positions describe dependency order. Up to eight workflow database operations may hold connections per API process, with a five-second deadline including the wait for a slot.

This path uses no queue, background task, worker, or Redis state. Two callers may perform the same bounded computation when they race, and a response timeout leaves the commit outcome uncertain. The documented same-key retry resolves that outcome.

## Local trust boundary

The API and web bind host ports on IPv4 loopback. The API validates the Host header and the production dashboard serves the local Host names. CORS is disabled. The workspace renders persisted values as text. Nginx proxies explicit read routes and routes five JSON actions through an exact-origin browser write boundary. Direct API mutations require bounded UTF-8 JSON and enforce local same-origin policy for browser requests. Application and proxy access logging are disabled so client-supplied URL values are omitted. Validation and storage errors use fixed codes. Real credentials belong only in the generated, private environment file. Submissions carry synthetic values, and the service has no way to determine whether an arbitrary JSON string contains a secret.

Database and Redis ports stay private. API, scheduler, workers, dashboard and Redis run as non-root with Linux capabilities dropped. PostgreSQL's standard image begins as root for volume setup and runs the database as `postgres`. Only bootstrap and preflight receive the administrator credential. The API, scheduler, workers and migration share the non-superuser database owner. Trust the host, Docker daemon and local port users. Access is unauthenticated and internal transport uses the Docker network without TLS. Public and multi-tenant deployment are outside this design. [M0 foundation decision](adr/0001-local-foundation.md)

## Milestone sequence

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

PostgreSQL is authoritative for both execution modes. Redis provides best-effort hints. Licensing is pending maintainer approval.
