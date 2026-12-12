"""Attempt transitions. Callers hold the parent run lock before changing rows."""

from dataclasses import dataclass
from uuid import UUID

import asyncpg

from nexus.retry_policy import LEASE_SECONDS


@dataclass(frozen=True)
class Claim:
    run_id: UUID
    task_id: str
    position: int
    worker_id: UUID
    token: UUID
    definition: str
    outputs: dict[str, str]
    number: int
    timeout_seconds: int

    @property
    def fence(self) -> tuple[UUID, int, int, UUID, UUID]:
        return self.run_id, self.position, self.number, self.worker_id, self.token


# tick is a single observation of the database clock after the caller locks the run.
TICK = "tick AS MATERIALIZED (SELECT clock_timestamp() AS stamp)"
LIVE = """
    a.run_id = $1 AND a.position = $2 AND a.number = $3
    AND a.worker_id = $4 AND a.claim_token = $5 AND a.status = 'running'
    AND a.lease_expires_at > tick.stamp AND a.execution_deadline > tick.stamp
    AND EXISTS (
        SELECT 1 FROM distributed_tasks t WHERE t.run_id = a.run_id
            AND t.position = a.position AND t.status = 'running' AND t.attempt_count = a.number
    )
"""
# With at most five attempts, the four delays are 1, 2, 4 and 8 seconds.
BACKOFF = "(1 << (a.number - 1)) * interval '1 second'"


async def heartbeat(conn: asyncpg.Connection, claim: Claim) -> bool:
    changed = await conn.fetchval(
        f"""
        WITH {TICK}, renewed AS (
            UPDATE distributed_attempts a
            SET lease_expires_at = LEAST(a.execution_deadline, GREATEST(
                    a.lease_expires_at, tick.stamp + $6 * interval '1 second'
                )),
                heartbeat_at = GREATEST(a.started_at, a.heartbeat_at, tick.stamp)
            FROM tick WHERE {LIVE}
            RETURNING a.lease_expires_at
        )
        UPDATE distributed_tasks SET claim_deadline = renewed.lease_expires_at
        FROM renewed WHERE run_id = $1 AND position = $2 RETURNING position
        """,
        *claim.fence,
        LEASE_SECONDS,
    )
    return changed is not None


async def complete(
    conn: asyncpg.Connection,
    claim: Claim,
    output: str | None,
    error: str | None,
) -> bool:
    changed = await conn.fetchval(
        f"""
        WITH {TICK}, closed AS (
            UPDATE distributed_attempts a
            SET status = CASE WHEN $7::text IS NULL THEN 'succeeded' ELSE 'failed' END,
                error_code = $7, finished_at = GREATEST(a.started_at, tick.stamp),
                retry_at = CASE WHEN $7 = 'synthetic_failure' AND r.retry_synthetic_failure
                    AND a.number < r.max_attempts
                    THEN GREATEST(a.started_at, tick.stamp) + {BACKOFF} END
            FROM tick, distributed_runs r WHERE {LIVE} AND r.id = a.run_id
            RETURNING a.status, a.error_code, a.finished_at, a.retry_at
        )
        UPDATE distributed_tasks t
        SET status = CASE WHEN closed.retry_at IS NOT NULL THEN 'retry_wait' ELSE closed.status END,
            next_eligible_at = closed.retry_at, output = $6,
            error_code = CASE WHEN closed.retry_at IS NULL THEN closed.error_code END,
            finished_at = CASE WHEN closed.retry_at IS NULL THEN closed.finished_at END
        FROM closed WHERE t.run_id = $1 AND t.position = $2 RETURNING t.position
        """,
        *claim.fence,
        output,
        error,
    )
    return changed is not None


async def expire(conn: asyncpg.Connection, run_id: UUID) -> None:
    # When both clocks are due, classify by the first boundary. At equality the
    # execution deadline wins. Null deadlines are migrated M2 ownership.
    await conn.execute(
        f"""
        WITH {TICK}, due AS (
            SELECT a.position, a.number,
                CASE WHEN a.execution_deadline <= a.lease_expires_at THEN 'execution_timeout'
                    ELSE 'worker_lost' END AS reason
            FROM distributed_attempts a JOIN distributed_tasks t USING (run_id, position)
            CROSS JOIN tick
            WHERE a.run_id = $1 AND a.status = 'running' AND t.status = 'running'
                AND t.attempt_count = a.number
                AND (a.execution_deadline IS NULL OR a.lease_expires_at <= tick.stamp
                    OR a.execution_deadline <= tick.stamp)
        ), closed AS (
            UPDATE distributed_attempts a
            SET status = due.reason, error_code = due.reason,
                finished_at = GREATEST(a.started_at, tick.stamp),
                retry_at = CASE WHEN a.number < r.max_attempts
                    THEN GREATEST(a.started_at, tick.stamp) + {BACKOFF} END
            FROM due, tick, distributed_runs r
            WHERE a.run_id = $1 AND r.id = a.run_id AND a.position = due.position AND a.number = due.number
            RETURNING a.position, a.error_code, a.finished_at, a.retry_at
        )
        UPDATE distributed_tasks t
        SET status = CASE WHEN closed.retry_at IS NOT NULL THEN 'retry_wait' ELSE 'failed' END,
            next_eligible_at = closed.retry_at,
            error_code = CASE WHEN closed.retry_at IS NULL THEN closed.error_code END,
            finished_at = CASE WHEN closed.retry_at IS NULL THEN closed.finished_at END
        FROM closed WHERE t.run_id = $1 AND t.position = closed.position
        """,
        run_id,
    )
