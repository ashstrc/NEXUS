# Distributed execution API v1

M2 adds a durable execution mode for the same immutable workflow versions and pure handlers documented for M1. Use synthetic definitions, outputs, and idempotency keys. [Workflow contract](workflows-v1.md)

## Endpoints

Use `http://127.0.0.1:8766` for direct API access. The dashboard on port 3001 exposes only GET/HEAD for these paths under `/api/v1`.

| Request | Result |
| --- | --- |
| `POST /v1/distributed-runs` | **202** on admission. The body is exactly `{"version_id":"<version UUID>"}` with an `Idempotency-Key` header. The response is run metadata and a relative `Location`. |
| `GET /v1/distributed-runs` | **200** with `items` and `next_cursor`, ordered by ascending run UUID. Default `limit=20`, range 1–50. Continue with `?limit=20&cursor=<next_cursor>`. |
| `GET /v1/distributed-runs/{run_id}` | **200** with metadata and all tasks in topological position order, limited to 64. The response reads one consistent PostgreSQL snapshot. |

Metadata contains `id`, `version_id`, `status`, `created_at`, `started_at` and `finished_at`. The last two timestamps are null until their transitions. Each task has `position`, `task_id`, `depends_on`, `status`, `worker_id`, `claim_deadline`, `ready_at`, `started_at`, `finished_at`, `output` and `error_code`. Worker UUID and claim deadline become available at claim and remain in history. Timestamps are UTC ISO 8601. A JSON null output can be a successful result. Status distinguishes it from absent output. Claim tokens and idempotency keys are private to the database.

The same key and normalized UUID return **200** with the current metadata of the original run. Keys follow the M1 length and character rules, with a separate namespace for distributed runs. A different UUID using an already committed distributed key returns **409** with `idempotency_conflict`. If submission loses its response, replay the original body and key. A distinct key creates a new distributed run. An invalid or rolled-back submission leaves its key unused.

The queue can hold 128 active distributed runs with up to 64 tasks each. Full admission returns **429** with `queue_full`. Replays of admitted runs still work at capacity. Retry a rejected admission using the same key after progress. A missing version or run returns **404** with `not_found`. Invalid requests follow M1's strict JSON, size, Host and same-origin checks. Storage failures and operation deadlines return **503** with `storage_unavailable`. Errors use `{"error":"<code>"}` without request data.

## State transitions

| Record | Allowed transitions |
| --- | --- |
| Run | `queued` on admission. `running` at the first claim. `succeeded` when all tasks succeed, or `failed` when every task is terminal and at least one task failed. |
| Task | `pending` on admission. The scheduler marks it `ready` when every direct dependency succeeded, or `skipped` with `dependency_failed` if a prerequisite failed or was skipped. |
| Claimed task | `ready → running` on claim. `running → succeeded` on a valid result or `running → failed` on a handler error or expired ownership. Handler errors are `synthetic_failure` and `result_limit`. The scheduler records expiry as `worker_lost`. |

Terminal records leave scheduling and cannot be changed by normal API, scheduler or worker operations. Independent branches can complete after a peer has failed. Positions describe dependencies and ordering of displayed records. Execution of eligible tasks can overlap and their completion order depends on worker progress.

Worker ownership lasts 30 seconds by the PostgreSQL clock. Completion must match owner and token and pass the unexpired predicate while holding the run lock. If the worker dies or loses database access, expiry can fail a task whose result never committed. The scheduler does not reassign an expired claim. Network failure at commit can leave the result uncertain until durable state is read. This model gives fenced committed outcomes and no exactly-once computation guarantee.

## Reproduce

From the repository root, start the local stack and run:

```bash
python3 -m scripts.distributed_examples --web http://127.0.0.1:3001
```

The two synthetic diamonds print actual run IDs, task states, and worker UUIDs. The successful join outputs `{"left":3,"right":7}`. In the failed run, `left` reports `synthetic_failure`, `right` still outputs `7`, and `join` is skipped. The script replays each submission and verifies terminal readback from both the API and dashboard proxy. Each example is small, so a single worker may finish several tasks before a peer claims one.

```bash
bash scripts/test_postgres.sh -s -k 'two_worker_processes'
```

This test blocks two test subprocesses inside the worker execution path after they claim the independent roots. Before releasing either barrier, it checks both distinct OS process IDs, both persisted worker UUIDs, and the unclaimed join. One case drains a worker on SIGTERM and restarts the scheduler. The other kills a worker and advances its persisted deadline in the disposable test database to exercise expiry without a 30-second test sleep. The harness is excluded from the production image. These are coordination checks with controlled overlap.

Use `--save /tmp/nexus-runs.json` on the example command to save terminal responses. Stop with `docker compose down` to keep the volumes, restart with `docker compose up --detach --wait`, and use `--verify /tmp/nexus-runs.json` to check persistence. Use `docker compose up --detach --wait --scale worker=1` for one worker or `--scale worker=2` to restore the default.
