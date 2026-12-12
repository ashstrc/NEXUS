# Distributed execution API v1

Distributed runs reference the same immutable workflow versions and pure handlers as the M1 synchronous API. Use synthetic definitions, outputs and idempotency keys. [Workflow contract](workflows-v1.md)

## Endpoints

Use `http://127.0.0.1:8766` for direct API access. The dashboard on port 3001 proxies the two explicitly allowed read routes under `/api/v1`. Mutations use the direct API with strict JSON, local Host and same-origin checks.

| Request | Result |
| --- | --- |
| `POST /v1/distributed-runs` | **202** for admission with metadata and a relative `Location`. Requires `Idempotency-Key` and a body with `version_id` and optional `policy`. |
| `GET /v1/distributed-runs` | **200** with `items` and `next_cursor`, ordered by ascending run UUID. Default limit 20, range 1–50. Continue with `?limit=20&cursor=<next_cursor>`. |
| `GET /v1/distributed-runs/{run_id}` | **200** with metadata and up to 64 position-ordered tasks, each with up to 5 number-ordered attempts. The complete detail reads one consistent PostgreSQL snapshot. |
| `POST /v1/distributed-runs/{run_id}/cancel` | Send the empty JSON object `{}`. **200** with metadata for a newly cancelled run or its idempotent replay. **409** with `run_terminal` if completed task outcomes already determine success or failure. |

The existing submission form `{"version_id":"<UUID>"}` selects the default policy. To override defaults, supply a strict object with any of these fields.

| Policy field | Default | Bounds and behavior |
| --- | --- | --- |
| `max_attempts` | 3 | Integer 1–5 per task, including its first attempt. |
| `attempt_timeout_seconds` | 60 | Integer 1–120 per attempt. The absolute deadline is fixed at claim. |
| `retry_synthetic_failure` | false | Boolean opt-in for retrying the deterministic `fail` handler in synthetic tests. This handler fails each attempt. |

Policies use normalized defaults. Same key, version and normalized policy return **200** with current metadata. Any differing version or policy for that key returns **409** with `idempotency_conflict`. Existing M2 keys replay with the default policy. M1 continues to use its own key namespace. After a lost response replay the original key and body. Failed validation and rolled-back submissions leave the key unused. The 128-active-run cap returns **429** with `queue_full`. Replays continue to work at capacity. Missing resources return **404** with `not_found`. Invalid policy or cancel bodies return **422** with `invalid_run_request` or `invalid_cancellation_request`. Storage operation failures return **503** with `storage_unavailable`.

Run metadata retains `id`, `version_id`, `status`, `created_at`, `started_at` and `finished_at`, and adds the normalized `policy` and `cancelled_at`. `started_at` stays null if cancelled before a claim. Run states add `cancelled` to `queued`, `running`, `succeeded` and `failed`.

Tasks retain their legacy fields. `worker_id`, `started_at` and `claim_deadline` now describe the most recent attempt. `claim_deadline` is the ownership lease expiry. Task details add `attempt_count`, `next_eligible_at` and `attempts`. History lists `number`, `worker_id`, `status`, `started_at`, `heartbeat_at`, `lease_expires_at`, `execution_deadline`, `finished_at`, `retry_at` and `error_code`. Historical M2 attempts have null execution deadline and heartbeat. Lease tokens and idempotency keys are private. All timestamps are UTC ISO 8601. JSON null can be a successful output. Use the task status to distinguish it from an absent output.

## Recovery and terminal states

Each attempt can end as `succeeded`, `failed`, `worker_lost`, `execution_timeout` or `cancelled`. The scheduler retries worker loss and execution timeout while the task has budget. The default handler errors `synthetic_failure` and `result_limit` are permanent. The policy above can additionally retry `synthetic_failure`. Backoff is 1, 2, 4 and 8 seconds after attempts 1–4. During `retry_wait`, dependents of the same task remain gated. The next attempt obtains a new token and resets the deadline. A terminal failure causes downstream skips, and independent branches can finish. The run completes after all tasks reach terminal states. Cancellation fences active attempts and labels all remaining work `cancelled`, retaining previous task outputs.

Clients that validate status enums should accept task states `retry_wait` and `cancelled`, run state `cancelled`, and terminal codes `execution_timeout` and `cancelled`. M3 permits recomputation after a lost claim within the attempt cap. [Transactions, lease clocks and upgrade](adr/0003-recovery.md)

## Reproduce

From the repository root after starting the local stack:

```bash
python3 -m scripts.distributed_examples --web http://127.0.0.1:3001
python3 -m scripts.recovery_examples --web http://127.0.0.1:3001
bash scripts/test_postgres.sh -s -k process_level_recovery_and_cooperative_stop
```

The first command runs the successful and permanently failing diamonds and prints worker UUIDs. The second observes a persisted retry deadline, confirms the dependent is still pending, and cancels the run twice to verify replay. The process harness kills a worker after its heartbeat, restarts the scheduler, and uses the real ten-second lease and one-second backoff. A different worker completes attempt 2. The test resubmits the original fence and checks that history and the replacement result stay intact. The timeout and cancellation cases use cooperative, test-only barriers. Other integration cases advance timestamps in disposable storage to exercise races and exact backoff without sleeping.

Compose defaults to two worker replicas. Use `docker compose up --detach --wait --scale worker=1` for one worker. Use `--save /tmp/nexus-runs.json` and `--verify /tmp/nexus-runs.json` with the distributed examples to check durability across `docker compose down` and restart with the same volumes.
