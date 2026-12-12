# ADR 0002 · PostgreSQL scheduling and fenced ownership

**Status** Accepted for the M2 implementation.

## Decision

Keep `workflow_versions` and M1 reference history unchanged. Store distributed runs and tasks in additive tables. Every run points to its exact immutable version. Task rows hold the topological position and direct dependency IDs captured at admission. The worker reads the pinned handler and bounded outputs of successful dependencies before committing the claim.

## Transactions and lock order

1. Admission takes one transaction-scoped advisory lock at READ COMMITTED, looks up the key, checks the active run cap and inserts the run plus all tasks in one transaction. Existing-run operations never take that advisory lock. Reducing the queue by finalization can race with admission, which may conservatively reject at capacity.
2. Claim takes a single eligible run row with `FOR UPDATE SKIP LOCKED`, preferring older runs, and selects its lowest ready position in a fresh statement. All existing-run mutations acquire the parent before touching task rows. Claims from the same run briefly serialize, and the database lock is released before handler execution. The worker reads dependencies that are already terminal and commits a unique UUID token with its process UUID and deadline.
3. Completion takes the same parent lock, then conditionally updates exactly the running position if owner, token and database expiry predicate still match. The task result and request to reconcile are one commit. Duplicate, mismatched and expired completions affect zero rows. Expiry and completion use the same parent lock. The expiry boundary is the database clock at the guarded transition.
4. Reconciliation locks up to 16 due runs in order of reconciliation deadline and UUID, skipping locked rows. For each run it expires old claims and reads at most 64 tasks in topological order. It propagates skips, promotes eligible tasks, and checks terminality against the resulting states. It puts active runs at the back of the due schedule with a one-second delay. A completed task makes its run due immediately in the same transaction. If reconciliation races with two sibling completions, a completion after the scan makes the parent due again. Run finalization is serialized with every task mutation.
5. Run detail reads metadata and task rows in one read-only REPEATABLE READ transaction. Lists use bounded UUID keyset pages. Durable history can grow with successful admissions over time. The cap applies to active work.

Run-row locking gives one lock order and a straightforward snapshot of all prerequisites. It trades short claim and completion serialization within a run for simpler coordination. The design targets one local PostgreSQL instance and small DAGs with a 128-run admission cap. A pass is bounded at 16 × 64 tasks. API operations share eight PostgreSQL connection slots and a five-second deadline. Each scheduler and worker makes at most one PostgreSQL operation at a time. Workers execute one pure handler at a time. SIGTERM stops new iterations and a worker drains an already committed claim. Compose gives the process 12 seconds to exit. Abrupt death is recorded through fixed ownership expiry.

## Redis hints

The single stream `nexus:m2:wakeups` holds at most 256 entries using exact MAXLEN trimming. Each entry contains one run UUID and no workflow payload or key. Admission, completion and readiness promotion can publish **after** their PostgreSQL commits. Publishing is best-effort with a 250 ms limit. Hints trigger an ordinary database scan and the UUID provides no authority.

Scheduler and workers each use an independent in-memory XREAD cursor with count 32 and 500 ms blocking reads. They use no consumer groups, acknowledgements or pending entry lists. Reconnection can replay retained hints or miss trimmed hints because PostgreSQL is polled on every loop. Idle loops have a short minimum delay and use an interruptible fallback wait when Redis is absent. The Redis connection reconnects on the next operation. Readiness retains the M0 PostgreSQL and Redis probes. M2 processing depends only on PostgreSQL.

M3 is reserved for retry policy, renewable ownership as appropriate, cancellation, general task timeouts, and broader recovery. M2 ownership expiry terminates a task and lets independent work continue.
