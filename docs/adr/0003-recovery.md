# ADR 0003 · Durable attempts and crash recovery

**Status** Accepted for the M3 implementation. This extends [the M2 coordination decision](0002-distributed-coordination.md).

## State and ownership

A task records the latest claim and its durable outcome. A separate row keyed by run, task position and attempt number records each ownership interval. The attempt keeps its worker UUID, private unique token, start, latest heartbeat, lease expiry, fixed execution deadline, finish, scheduler reason and retry eligibility. PostgreSQL enforces at most one running attempt per task. The coordinator retains the output of the successful task as a single bounded value.

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> ready: all prerequisites succeeded
    pending --> skipped: prerequisite terminally failed
    ready --> running: allocate attempt
    running --> retry_wait: retryable attempt ended with budget
    retry_wait --> ready: due time reached
    running --> succeeded: fenced success
    running --> failed: permanent error or exhausted attempts
    pending --> cancelled
    ready --> cancelled
    retry_wait --> cancelled
    running --> cancelled
```

Every claim, heartbeat, completion, expiry, retry promotion or cancellation locks the parent run before modifying attempt or task rows. Claims skip locked parents and select a ready position in a fresh statement. The claim and incremented attempt number commit together. Each handler runs outside a database transaction. Completion and renewal match the live attempt number, worker and token and require both cutoffs to remain in the future using a single PostgreSQL clock observation after the parent lock. A late result leaves the current attempt and task unchanged. On an ambiguous commit result the worker abandons the operation. PostgreSQL either holds the committed outcome or retains the old claim for reconciliation. The operator can read durable state.

Heartbeat renews ownership by at most ten seconds from PostgreSQL time and caps it at the fixed attempt execution deadline. The scheduler checks both cutoffs on bounded scans. The earlier cutoff determines the reason. Equal cutoffs produce `execution_timeout`. Expiry atomically closes the attempt and places the task into `retry_wait` with a durable eligibility timestamp, or fails it when the budget is exhausted. Reconciliation promotes due retries and runs dependency resolution after these transitions. It skips descendants only for permanent task failure or dependency skips. Durable due times survive scheduler restarts and Redis outages. With a cap of 128 active runs, a pass locks at most 16 runs and reads at most 64 tasks per run. Complete results and retry transitions use the same lock ordering as cancellation.

## Cancellation and shutdown

Cancellation linearizes at the parent lock and commits the run, unfinished tasks and active attempts together. It clears retry eligibility, leaves already finished tasks and attempts in history, and invalidates every outstanding token. If the final task committed first and all tasks are terminal, cancellation returns a terminal conflict while the scheduler finalizes the outcome. When any work remains, a cancellation may preserve completed results alongside cancelled tasks. It cannot undo computation already performed.

Workers schedule the pure handler on a single background thread and lease renewal independently on the asyncio event loop. A timed-out worker or one that loses ownership abandons the result and stops awaiting the executor. An async executor can cancel cooperatively, as verified by the test harness. A Python thread that has already entered a bounded pure handler can still finish locally. It cannot write its result after ownership loss. SIGTERM stops new claims and allows up to three seconds of cooperative drain before relinquishing local execution through normal expiry. A fenced database write already in progress has the existing five-second connection and transaction budget. Compose allows 16 seconds for process shutdown. Forced death leaves durable recovery to the scheduler. At-least-once computation is bounded by the attempt budget, and result writes are fenced.

Redis Streams and M0 readiness retain M2 behavior. Direct API requests and workers use the existing database connection budget. Each worker processes one task and can use a second connection briefly for renewal during completion. Worker heartbeats emit no notification or credential-bearing payload. Redis remains a wake-up hint channel.

## Upgrade

Quiesce the whole M2 stack with `docker compose down` before upgrading. Keep the same Compose project, `.env`, and named volumes. Revision `0004_attempts` adds policy and lifecycle fields and copies each historical M2 claim to attempt 1 using recorded values. The existing M2 lease expiry is known. Its execution deadline and heartbeat history are null because M2 did not record them. Terminal run, task, immutable definition and idempotency history retains its IDs and original values. Pending and ready work remains eligible.

M3 never accepts heartbeat or result writes for an outstanding M2 claim. Reconciliation treats it as lost ownership using the original lease metadata and the database observation time for the newly recorded loss. It can retry under the default policy. Existing M2 terminal failures remain terminal. This is a quiesced upgrade. M2 and M3 workers must not run concurrently against the same database. The migration scans and copies historical claim rows, so elapsed upgrade time depends on the volume of history.
