"""Durable queue, claims and reconciliation on PostgreSQL."""

import json
from dataclasses import dataclass
from uuid import UUID, uuid4

import asyncpg

from nexus.workflow import MAX_TASKS, ContractError, Definition, build_graph
from nexus.workflow_store import Item, WorkflowStore, item, page, required

MAX_ACTIVE_RUNS = 128
ADMISSION_LOCK = 640097202
CLAIM_SECONDS = 30
RECONCILE_BATCH = 16
TERMINAL = {"succeeded", "failed", "skipped"}
RUN_FIELDS = "id, version_id, status, created_at, started_at, finished_at"


@dataclass(frozen=True)
class Claim:
    run_id: UUID
    task_id: str
    position: int
    worker_id: UUID
    token: UUID
    definition: str
    outputs: dict[str, str]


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

    async def submit(self, version_id: UUID, key: str) -> tuple[Item, bool]:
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
                if existing["version_id"] != version_id:
                    raise ContractError("idempotency_conflict", 409)
                return item(existing), False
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
                INSERT INTO distributed_runs (id, version_id, idempotency_key)
                VALUES ($1, $2, $3) RETURNING {RUN_FIELDS}
                """,
                    run_id,
                    version_id,
                    key,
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
            return item(run), True

    async def claim(self, worker_id: UUID) -> Claim | None:
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            # All existing-run mutations lock the parent before any of its task rows.
            run = await conn.fetchrow(
                """
                SELECT id, version_id FROM distributed_runs r
                WHERE status IN ('queued', 'running')
                    AND EXISTS (
                        SELECT 1 FROM distributed_tasks
                        WHERE run_id = r.id AND status = 'ready'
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
                SELECT task_id, position, depends_on FROM distributed_tasks
                WHERE run_id = $1 AND status = 'ready' ORDER BY position LIMIT 1
                """,
                run_id,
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
            # Set the deadline at the end of claim preparation using database time.
            await conn.execute(
                """
                UPDATE distributed_tasks
                SET status = 'running', worker_id = $3, claim_token = $4,
                    started_at = GREATEST(ready_at, clock_timestamp()),
                    claim_deadline = GREATEST(ready_at, clock_timestamp()) + $5 * interval '1 second'
                WHERE run_id = $1 AND position = $2 AND status = 'ready'
                """,
                run_id,
                task["position"],
                worker_id,
                token,
                CLAIM_SECONDS,
            )
            return Claim(
                run_id,
                task["task_id"],
                task["position"],
                worker_id,
                token,
                definition,
                {parent["task_id"]: parent["output"] for parent in parents},
            )

    async def complete(
        self, claim: Claim, *, output: str | None, error: str | None
    ) -> bool:
        async with (
            self.database.connection() as conn,
            conn.transaction(isolation="read_committed"),
        ):
            await conn.fetchval(
                "SELECT id FROM distributed_runs WHERE id = $1 FOR UPDATE", claim.run_id
            )
            changed = await conn.fetchval(
                """
                UPDATE distributed_tasks
                SET status = $5, output = $6, error_code = $7,
                    finished_at = GREATEST(started_at, clock_timestamp())
                WHERE run_id = $1 AND position = $2 AND worker_id = $3
                    AND claim_token = $4 AND status = 'running'
                    AND claim_deadline > clock_timestamp()
                RETURNING position
                """,
                claim.run_id,
                claim.position,
                claim.worker_id,
                claim.token,
                "succeeded" if error is None else "failed",
                output,
                error,
            )
            if changed is None:
                return False
            await conn.execute(
                "UPDATE distributed_runs SET reconcile_at = clock_timestamp() WHERE id = $1",
                claim.run_id,
            )
            return True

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
                await conn.execute(
                    """
                    UPDATE distributed_tasks SET status = 'failed', error_code = 'worker_lost',
                        finished_at = GREATEST(started_at, clock_timestamp())
                    WHERE run_id = $1 AND status = 'running' AND claim_deadline <= clock_timestamp()
                    """,
                    run_id,
                )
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
        return page(rows, limit, "id")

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
                    ready_at, started_at, finished_at, output, error_code
                FROM distributed_tasks WHERE run_id = $1 ORDER BY position LIMIT $2
                """,
                run_id,
                MAX_TASKS,
            )
            return {
                **item(run),
                "tasks": [
                    {
                        **item(task),
                        "output": json.loads(task["output"])
                        if task["output"] is not None
                        else None,
                    }
                    for task in tasks
                ],
            }
