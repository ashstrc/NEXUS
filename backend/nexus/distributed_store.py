"""Durable queue, claims and reconciliation on PostgreSQL."""

import json
from uuid import UUID, uuid4

import asyncpg
from pydantic import JsonValue

from nexus import attempts
from nexus.attempts import Claim as Claim
from nexus.retry_policy import LEASE_SECONDS, MAX_ATTEMPTS, RetryPolicy
from nexus.workflow import MAX_TASKS, ContractError, Definition, build_graph
from nexus.workflow_store import Item, WorkflowStore, item, page, required

MAX_ACTIVE_RUNS = 128
ADMISSION_LOCK = 640097202
RECONCILE_BATCH = 16
TERMINAL = {"succeeded", "failed", "skipped"}
POLICY_FIELDS = ("max_attempts", "attempt_timeout_seconds", "retry_synthetic_failure")
RUN_FIELDS = (
    "id, version_id, status, created_at, started_at, finished_at, cancelled_at, "
    + ", ".join(POLICY_FIELDS)
)


def run_item(run: Item) -> Item:
    policy = {field: run.pop(field) for field in POLICY_FIELDS}
    return {**run, "policy": policy}


def dependency_transitions(tasks: list[asyncpg.Record]) -> list[tuple[str, int]]:
    """Walk persisted topological order, propagating skips within the pass."""
    statuses = {task["task_id"]: task["status"] for task in tasks}
    changes = []
    for task in tasks:
        if task["status"] != "pending":
            continue
        upstream = {statuses[parent] for parent in task["depends_on"]}
        if upstream & {"failed", "skipped"}:
            status = "skipped"
        elif upstream <= {"succeeded"}:
            status = "ready"
        else:
            continue
        changes.append((status, task["position"]))
        statuses[task["task_id"]] = status
    return changes


class DistributedStore:
    def __init__(self, database: WorkflowStore) -> None:
        self.database = database

    async def submit(
        self, version_id: UUID, key: str, policy: RetryPolicy
    ) -> tuple[Item, bool]:
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            # A single admission lock covers key lookup, active count and insertion.
            # No operation that locks a run acquires this lock.
            await conn.execute("SELECT pg_advisory_xact_lock($1)", ADMISSION_LOCK)
            existing = await conn.fetchrow(
                f"SELECT {RUN_FIELDS} FROM distributed_runs WHERE idempotency_key = $1",
                key,
            )
            if existing is not None:
                if existing["version_id"] != version_id or any(
                    existing[name] != getattr(policy, name) for name in POLICY_FIELDS
                ):
                    raise ContractError("idempotency_conflict", 409)
                return run_item(item(existing)), False
            version = required(
                await conn.fetchrow(
                    "SELECT definition FROM workflow_versions WHERE id = $1",
                    version_id,
                )
            )
            count = await conn.fetchval(
                "SELECT count(*) FROM distributed_runs WHERE status IN ('queued', 'running')"
            )
            if count >= MAX_ACTIVE_RUNS:
                raise ContractError("queue_full", 429)
            graph = build_graph(Definition.model_validate_json(version["definition"]))
            run_id = uuid4()
            run = required(
                await conn.fetchrow(
                    f"""
                INSERT INTO distributed_runs
                    (id, version_id, idempotency_key, max_attempts, attempt_timeout_seconds, retry_synthetic_failure)
                VALUES ($1, $2, $3, $4, $5, $6) RETURNING {RUN_FIELDS}
                """,
                    run_id,
                    version_id,
                    key,
                    policy.max_attempts,
                    policy.attempt_timeout_seconds,
                    policy.retry_synthetic_failure,
                )
            )
            await conn.executemany(
                """
                INSERT INTO distributed_tasks (run_id, position, task_id, depends_on)
                VALUES ($1, $2, $3, $4)
                """,
                [
                    (run_id, position, task.id, sorted(task.depends_on))
                    for position, task in enumerate(graph.ordered_tasks)
                ],
            )
            return run_item(item(run)), True

    async def claim(self, worker_id: UUID) -> Claim | None:
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            # All existing-run mutations lock the parent before any of its task rows.
            run = await conn.fetchrow(
                """
                SELECT id, version_id, max_attempts, attempt_timeout_seconds FROM distributed_runs r
                WHERE status IN ('queued', 'running')
                    AND EXISTS (
                        SELECT 1 FROM distributed_tasks
                        WHERE run_id = r.id AND status = 'ready' AND attempt_count < r.max_attempts
                    )
                ORDER BY created_at, id LIMIT 1 FOR UPDATE OF r SKIP LOCKED
                """
            )
            if run is None:
                return None
            run_id: UUID = run["id"]
            # New statement after the parent lock. A candidate selected against an
            # earlier snapshot may already have lost its last ready task.
            task = await conn.fetchrow(
                """
                SELECT task_id, position, depends_on, attempt_count, ready_at FROM distributed_tasks
                WHERE run_id = $1 AND status = 'ready' AND attempt_count < $2 ORDER BY position LIMIT 1
                """,
                run_id,
                run["max_attempts"],
            )
            if task is None:
                return None
            definition: str = await conn.fetchval(
                "SELECT definition FROM workflow_versions WHERE id = $1",
                run["version_id"],
            )
            parents = await conn.fetch(
                """
                SELECT task_id, output FROM distributed_tasks
                WHERE run_id = $1 AND task_id = ANY($2::text[]) AND status = 'succeeded'
                """,
                run_id,
                task["depends_on"],
            )
            await conn.execute(
                """
                UPDATE distributed_runs
                SET status = 'running', started_at = GREATEST(created_at, clock_timestamp())
                WHERE id = $1 AND status = 'queued'
                """,
                run_id,
            )
            token = uuid4()
            number = task["attempt_count"] + 1
            timeout: int = run["attempt_timeout_seconds"]
            # Prepare the immutable attempt before updating its task projection.
            await conn.execute(
                """
                WITH stamp AS MATERIALIZED (SELECT GREATEST($7::timestamptz, clock_timestamp()) AS started),
                claimed AS (
                    INSERT INTO distributed_attempts
                        (run_id, position, number, worker_id, claim_token, status,
                         started_at, lease_expires_at, execution_deadline)
                    SELECT $1, $2, $3, $4, $5, 'running', started,
                        started + LEAST($6::int, $8::int) * interval '1 second',
                        started + $8::int * interval '1 second' FROM stamp
                    RETURNING started_at, lease_expires_at
                )
                UPDATE distributed_tasks SET status = 'running', worker_id = $4, claim_token = $5,
                    started_at = claimed.started_at, claim_deadline = claimed.lease_expires_at,
                    attempt_count = $3
                FROM claimed WHERE run_id = $1 AND position = $2 AND status = 'ready'
                """,
                run_id,
                task["position"],
                number,
                worker_id,
                token,
                LEASE_SECONDS,
                task["ready_at"],
                timeout,
            )
            return Claim(
                run_id,
                task["task_id"],
                task["position"],
                worker_id,
                token,
                definition,
                {parent["task_id"]: parent["output"] for parent in parents},
                number,
                timeout,
            )

    async def heartbeat(self, claim: Claim) -> bool:
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            if not await self.lock_running(conn, claim.run_id):
                return False
            return await attempts.heartbeat(conn, claim)

    async def complete(
        self, claim: Claim, *, output: str | None, error: str | None
    ) -> bool:
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            if not await self.lock_running(conn, claim.run_id):
                return False
            if not await attempts.complete(conn, claim, output, error):
                return False
            await conn.execute(
                "UPDATE distributed_runs SET reconcile_at = clock_timestamp() WHERE id = $1",
                claim.run_id,
            )
            return True

    async def lock_running(self, conn: asyncpg.Connection, run_id: UUID) -> bool:
        status: str | None = await conn.fetchval(
            "SELECT status FROM distributed_runs WHERE id = $1 FOR UPDATE",
            run_id,
        )
        return status == "running"

    async def cancel(self, run_id: UUID) -> Item:
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            run = required(
                await conn.fetchrow(
                    f"SELECT {RUN_FIELDS} FROM distributed_runs WHERE id = $1 FOR UPDATE",
                    run_id,
                )
            )
            if run["status"] == "cancelled":
                return run_item(item(run))
            if run["status"] in {"succeeded", "failed"} or not await conn.fetchval(
                """
                SELECT EXISTS (SELECT 1 FROM distributed_tasks WHERE run_id = $1
                    AND status IN ('pending', 'ready', 'running', 'retry_wait'))
                """,
                run_id,
            ):
                raise ContractError("run_terminal", 409)
            # Preserve committed results and timestamps. One instant describes the
            # cancellation; round upward for a backward shift in the wall clock.
            stamp = await conn.fetchval(
                """
                SELECT GREATEST(clock_timestamp(), $2::timestamptz, $3::timestamptz,
                    max(started_at), max(finished_at)) FROM distributed_tasks WHERE run_id = $1
                """,
                run_id,
                run["created_at"],
                run["started_at"],
            )
            await conn.execute(
                """
                UPDATE distributed_attempts SET status = 'cancelled', error_code = 'cancelled', finished_at = $2
                WHERE run_id = $1 AND status = 'running'
                """,
                run_id,
                stamp,
            )
            await conn.execute(
                """
                UPDATE distributed_tasks SET status = 'cancelled', error_code = 'cancelled',
                    finished_at = $2, next_eligible_at = NULL
                WHERE run_id = $1 AND status IN ('pending', 'ready', 'running', 'retry_wait')
                """,
                run_id,
                stamp,
            )
            cancelled = required(
                await conn.fetchrow(
                    f"""
                UPDATE distributed_runs SET status = 'cancelled', finished_at = $2, cancelled_at = $2,
                    reconcile_at = NULL WHERE id = $1 RETURNING {RUN_FIELDS}
                """,
                    run_id,
                    stamp,
                )
            )
            return run_item(item(cancelled))

    async def reconcile(self) -> UUID | None:
        """Reconcile a fair, bounded slice and return one broadcast hint if work opened."""
        hint = None
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            runs = await conn.fetch(
                """
                SELECT id FROM distributed_runs
                WHERE reconcile_at <= statement_timestamp()
                ORDER BY reconcile_at, id LIMIT $1 FOR UPDATE SKIP LOCKED
                """,
                RECONCILE_BATCH,
            )
            for run in runs:
                run_id: UUID = run["id"]
                await attempts.expire(conn, run_id)
                promoted = await conn.execute(
                    """
                    UPDATE distributed_tasks SET status = 'ready', next_eligible_at = NULL
                    WHERE run_id = $1 AND status = 'retry_wait' AND next_eligible_at <= clock_timestamp()
                    """,
                    run_id,
                )
                if promoted != "UPDATE 0":
                    hint = run_id
                tasks = await conn.fetch(
                    """
                    SELECT task_id, position, depends_on, status FROM distributed_tasks
                    WHERE run_id = $1 ORDER BY position
                    """,
                    run_id,
                )
                changes = dependency_transitions(tasks)
                if changes:
                    await conn.executemany(
                        """
                        UPDATE distributed_tasks SET status = $3,
                            ready_at = CASE WHEN $3 = 'ready' THEN clock_timestamp() END,
                            finished_at = CASE WHEN $3 = 'skipped' THEN clock_timestamp() END,
                            error_code = CASE WHEN $3 = 'skipped' THEN 'dependency_failed' END
                        WHERE run_id = $1 AND position = $2 AND status = 'pending'
                        """,
                        [(run_id, position, status) for status, position in changes],
                    )
                    if any(status == "ready" for status, _ in changes):
                        hint = run_id
                states = {task["position"]: task["status"] for task in tasks}
                states.update((position, status) for status, position in changes)
                if set(states.values()) <= TERMINAL:
                    await conn.execute(
                        """
                        UPDATE distributed_runs SET status = $2, reconcile_at = NULL,
                            finished_at = GREATEST(
                                started_at,
                                (SELECT max(finished_at) FROM distributed_tasks WHERE run_id = $1),
                                clock_timestamp()
                            )
                        WHERE id = $1
                        """,
                        run_id,
                        "succeeded"
                        if set(states.values()) == {"succeeded"}
                        else "failed",
                    )
                else:
                    await conn.execute(
                        "UPDATE distributed_runs SET reconcile_at = clock_timestamp() + interval '1 second' WHERE id = $1",
                        run_id,
                    )
        return hint

    async def list_runs(self, limit: int, cursor: UUID | None) -> Item:
        async with self.database.connection() as conn:
            if cursor is None:
                rows = await conn.fetch(
                    f"SELECT {RUN_FIELDS} FROM distributed_runs ORDER BY id LIMIT $1",
                    limit + 1,
                )
            else:
                rows = await conn.fetch(
                    f"SELECT {RUN_FIELDS} FROM distributed_runs WHERE id > $1 ORDER BY id LIMIT $2",
                    cursor,
                    limit + 1,
                )
        result = page(rows, limit, "id")
        result["items"] = [run_item(item(row)) for row in rows[:limit]]
        return result

    async def get_run(self, run_id: UUID) -> Item:
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="repeatable_read", readonly=True),
        ):
            run = required(
                await conn.fetchrow(
                    f"SELECT {RUN_FIELDS} FROM distributed_runs WHERE id = $1",
                    run_id,
                )
            )
            tasks = await conn.fetch(
                """
                SELECT position, task_id, depends_on, status, worker_id, claim_deadline,
                    ready_at, started_at, finished_at, output, error_code, attempt_count, next_eligible_at
                FROM distributed_tasks WHERE run_id = $1 ORDER BY position LIMIT $2
                """,
                run_id,
                MAX_TASKS,
            )
            history = await conn.fetch(
                """
                SELECT position, number, worker_id, status, started_at, heartbeat_at,
                    lease_expires_at, execution_deadline, finished_at, retry_at, error_code
                FROM distributed_attempts WHERE run_id = $1 ORDER BY position, number LIMIT $2
                """,
                run_id,
                MAX_TASKS * MAX_ATTEMPTS,
            )
            by_position: dict[int, list[JsonValue]] = {}
            for record in history:
                entry = item(record)
                position: int = record["position"]
                del entry["position"]
                by_position.setdefault(position, []).append(entry)
            return {
                **run_item(item(run)),
                "tasks": [
                    {
                        **item(task),
                        "output": json.loads(task["output"])
                        if task["output"] is not None
                        else None,
                        "attempts": by_position.get(task["position"], []),
                    }
                    for task in tasks
                ],
            }
